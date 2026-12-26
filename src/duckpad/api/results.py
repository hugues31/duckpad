"""Results HTTP routes."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .. import column_impact, lineage_models, row_impact, schema_impact, schemas, table_lineage
from ..artifacts import CHUNK_SIZE
from ..column_documentation import inherited_columns, resolved_documentation
from ..execution.launch import launch_worktree
from ..execution.samples import Sample
from ..partition_storage import run_manifest
from ..run_view import (
    Run,
    RunDefinitions,
    RunNode,
    RunSummary,
    node_detail,
    run_definitions,
)
from ..types import Record
from ..util import Problem
from .context import Context
from .deps import PartitionQuery, requester
from .http import (
    Encoded,
    same_origin_download,
    typed,
    unless_abandoned,
    unless_unchanged,
)
from .runs import run_page, visible_run
from .security import (
    run_role,
    signed_in,
    worktree_role,
)


def router(ctx: Context) -> APIRouter:
    api = APIRouter()
    services = ctx.services
    store = ctx.services.store
    engine = ctx.services.engine
    access = ctx.access

    def abandon(worktree: str, environment: str) -> Callable[[threading.Event], None]:
        """Stop an explanation whose client disconnected."""
        return lambda canceled: services.lineage.abandon(worktree, environment, canceled)

    @api.get(
        "/api/worktrees/{worktree}/status",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def status(worktree: str, environment: str, request: Request) -> Response:
        return unless_unchanged(request, Encoded(engine.statuses(worktree, environment)))

    @api.get(
        "/api/worktrees/{worktree}/documentation/inherited-columns",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def inherited_documentation(worktree: str, environment: str = "dev") -> Encoded:
        snapshot = services.projects.snapshot(worktree, committed=True)
        return Encoded(
            {
                "revision": snapshot["revision"],
                "columns": inherited_columns(engine, worktree, environment, snapshot),
            }
        )

    @api.get(
        "/api/worktrees/{worktree}/documentation/resolved",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def get_resolved_documentation(worktree: str, request: Request, environment: str = "dev") -> Encoded:
        snapshot = services.projects.snapshot(worktree, committed=True)
        return Encoded(
            resolved_documentation(
                engine,
                worktree,
                environment,
                snapshot,
                user=request.state.user,
                include_readers=True,
            )
        )

    @api.put(
        "/api/worktrees/{worktree}/shared-descriptions",
        response_model=None,
        dependencies=[Depends(worktree_role("editor"))],
    )
    def save_shared_descriptions(
        worktree: str, data: schemas.SharedDescriptionUpdate, request: Request
    ) -> Record:
        return engine.shared_descriptions.save(
            worktree,
            request.state.user,
            connection=data.connection,
            kind=data.kind,
            schema=data.schema_name,
            name=data.name,
            entries=[
                (entry.target, entry.column, entry.description, entry.expected) for entry in data.entries
            ],
        )

    @api.get(
        "/api/worktrees/{worktree}/lineage/tables",
        response_model=lineage_models.TableLineage,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def tables(
        worktree: str,
        node: str,
        port: str | None = None,
        direction: str = "origin",
        environment: str = "dev",
    ) -> Encoded:
        if direction not in {"origin", "impact"}:
            raise Problem("Unknown lineage direction", 422)
        return Encoded(
            table_lineage.describe(
                services.projects.snapshot(worktree)["bundle"], node, port, direction, environment
            )
        )

    @api.get(
        "/api/worktrees/{worktree}/lineage/columns",
        response_model=lineage_models.ColumnLineage,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def columns(
        worktree: str,
        node: str,
        port: str | None = None,
        column: str | None = None,
        environment: str = "dev",
    ) -> Encoded:
        return Encoded(engine.column_lineage.describe(worktree, environment, node, port, column))

    @api.get(
        "/api/worktrees/{worktree}/lineage/impact",
        response_model=lineage_models.ColumnImpact,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def column_impact_plan(
        worktree: str,
        node: str,
        port: str,
        column: str,
        environment: str = "dev",
        name: str | None = None,
    ) -> Encoded:
        return Encoded(
            column_impact.inspect(engine, worktree, environment, node, port, column, new_name=name)[0]
        )

    @api.post(
        "/api/worktrees/{worktree}/lineage/simulate-type",
        response_model=lineage_models.TypeChangeImpact,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def simulate_type(worktree: str, data: schemas.TypeSimulation) -> Encoded:
        return Encoded(schema_impact.simulate(engine, worktree, **data.model_dump()))

    @api.post(
        "/api/worktrees/{worktree}/lineage/rename",
        response_model=None,
        dependencies=[Depends(worktree_role("editor"))],
    )
    def rename_column(worktree: str, data: schemas.ColumnRename) -> Record:
        return column_impact.rename(
            engine,
            worktree,
            data.environment,
            data.node,
            data.port,
            data.column,
            data.name,
            data.revision,
            data.token,
        )

    @api.post(
        "/api/worktrees/{worktree}/lineage/row-impact",
        response_model=lineage_models.RowImpactResult,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def row_impact_trace(worktree: str, data: schemas.RowImpact) -> Encoded:
        return Encoded(row_impact.trace(engine, worktree, **data.model_dump()))

    @api.post(
        "/api/worktrees/{worktree}/lineage/rows",
        response_model=lineage_models.ContributingRows,
        dependencies=[Depends(worktree_role("reader"))],
    )
    async def lineage_rows(worktree: str, data: schemas.LineageRows, request: Request) -> Encoded:
        def rows(canceled):
            return Encoded(
                services.lineage.contributing_rows(
                    worktree,
                    data.environment,
                    data.dataset,
                    data.row,
                    data.column,
                    data.input_dataset,
                    data.offset,
                    data.group,
                    data.context,
                    page_size=data.page_size,
                    partition_context=data.partition_context,
                    operand=data.operand,
                    search=data.search,
                    canceled=canceled,
                )
            )

        return await unless_abandoned(request, rows, abandon(worktree, data.environment))

    @api.post(
        "/api/worktrees/{worktree}/runs", response_model=Run, dependencies=[Depends(worktree_role("editor"))]
    )
    def launch(worktree: str, data: schemas.Launch, request: Request) -> Encoded:
        return typed(Run, visible_run(launch_worktree(services, worktree, data, requester(request)), request))

    @api.post(
        "/api/worktrees/{worktree}/draft-preview/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("editor"))],
    )
    def draft_preview(worktree: str, node: str, data: schemas.DraftPreview, request: Request) -> Encoded:
        """Compute a node's code on samples of its inputs without recording or publishing anything."""
        return Encoded(
            engine.draft_preview(
                worktree, data.environment, node, data.code, data.rows, request.state.user["id"]
            )
        )

    @api.get(
        "/api/worktrees/{worktree}/input-columns/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def input_columns(
        worktree: str, node: str, environment: str, partition: Annotated[PartitionQuery, Depends()]
    ) -> Encoded:
        return Encoded(engine.input_columns(worktree, environment, node, partition.context))

    @api.get("/api/runs", response_model=list[RunSummary], dependencies=[Depends(signed_in)])
    def runs(
        request: Request,
        worktree: str | None = None,
        include_jobs: bool = False,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
    ) -> Encoded:
        if worktree:
            access.worktree(request.state.user, worktree)
        rows = store.runs(
            request.state.user, worktree, include_jobs, limit=limit + 1, cursor=cursor, summary=True
        )
        return run_page(store, rows, limit)

    @api.get(
        "/api/worktrees/{worktree}/test-history/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def test_history(worktree: str, node: str, environment: str, limit: int = 10) -> list[Record]:
        return store.test_history(worktree, environment, node, limit)

    def run_record(run: str) -> Record:
        record = store.get("run", run)
        if not record:
            raise Problem("Execution not found", 404)
        return record

    @api.get("/api/runs/{run}", response_model=Run, dependencies=[Depends(run_role("reader"))])
    def get_run(run: str, request: Request) -> Encoded:
        return typed(Run, visible_run(run_record(run), request))

    @api.get(
        "/api/runs/{run}/nodes/{node}", response_model=RunNode, dependencies=[Depends(run_role("reader"))]
    )
    def get_run_node(run: str, node: str) -> Encoded:
        """One node's Log: the results header and Log tab read it instead of the whole run."""
        record = run_record(run)
        if node not in record.get("nodes", {}):
            raise Problem("This run did not include this node", 404)
        return typed(RunNode, node_detail(record, record["nodes"][node]))

    @api.get(
        "/api/runs/{run}/definitions",
        response_model=RunDefinitions,
        dependencies=[Depends(run_role("reader"))],
    )
    def get_run_definitions(run: str) -> Encoded:
        """The project definitions the run executed, which readers can also read in the Code tab."""
        return typed(RunDefinitions, run_definitions(run_record(run)))

    @api.post("/api/runs/{run}/cancel", response_model=Run, dependencies=[Depends(run_role("operator"))])
    def cancel(run: str, request: Request) -> Encoded:
        return typed(Run, visible_run(engine.cancel(run), request))

    @api.get(
        "/api/worktrees/{worktree}/partitions",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def partition_entries(
        worktree: str,
        environment: str,
        manifest: str | None = None,
        node: str | None = None,
        port: str = "result",
        cursor: str | None = None,
        limit: int = 50,
        search: str = "",
        status: str | None = None,
        run: str | None = None,
        key_hash: str | None = None,
    ) -> Record:
        if run:
            record = store.get("run", run)
            if not record:
                raise Problem("Run not found", 404)
            if record["worktree"] != worktree or record["environment"] != environment:
                raise Problem("Run does not belong to this context", 404)
            manifest = run_manifest(record)
        return engine.partitions.page(
            worktree,
            environment,
            manifest=manifest,
            node=node,
            port=port,
            cursor=cursor,
            limit=limit,
            search=search,
            status=status,
            run=run,
            key_hash=key_hash,
        )

    @api.get(
        "/api/worktrees/{worktree}/partition-attempts/{node}",
        response_model=RunNode,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def partition_attempt(
        worktree: str, node: str, environment: str, manifest: str, partition_id: str
    ) -> Encoded:
        """One key's latest attempt at a node, as the per-node view of its run."""
        record, state = engine.partitions.attempt(
            worktree, environment, node, {"manifest": manifest, "partition_id": partition_id}
        )
        return typed(RunNode, node_detail(record, state))

    @api.get(
        "/api/worktrees/{worktree}/compile/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def compile_sql(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
    ) -> list[Record]:
        selection = partition.context
        return engine.compile(
            worktree,
            environment,
            node,
            partition=engine.partitions.compile_entry(worktree, environment, selection)
            if selection
            else None,
        )

    @api.get(
        "/api/worktrees/{worktree}/exports/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def export_result(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
    ) -> Record:
        selection = partition.context
        return (
            engine.partitions.export_result(worktree, environment, node, selection)
            if selection
            else engine.export_result(worktree, environment, node)
        )

    @api.get(
        "/api/worktrees/{worktree}/exports/{node}/download",
        response_model=None,
        dependencies=[Depends(worktree_role("reader")), Depends(same_origin_download)],
    )
    def download_export(
        worktree: str,
        node: str,
        run: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
    ) -> StreamingResponse:
        opened = ExitStack()
        selection = partition.context
        stream, record = opened.enter_context(
            engine.partitions.open_export(worktree, environment, node, run, selection)
            if selection
            else engine.open_export(worktree, environment, node, run)
        )

        def chunks() -> Iterator[bytes]:
            try:
                while chunk := stream.read(CHUNK_SIZE):
                    yield chunk
            finally:
                opened.close()

        return StreamingResponse(
            chunks(),
            media_type=record["media_type"],
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(record["filename"], safe=""),
                "Content-Length": str(record["size"]),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(opened.close),
        )

    @api.get(
        "/api/worktrees/{worktree}/preview/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def preview(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
        port: str = "result",
        limit: int = 100,
        offset: int = 0,
        search: str = "",
        filter: str = "",
        order: str = "[]",
        method: str = "first",
        rows: int | None = None,
        seed: int = 0,
        columns: str | None = None,
    ) -> Encoded:
        try:
            order_values = json.loads(order)
        except ValueError as error:
            raise Problem("Invalid sample order") from error
        only = None
        if columns is not None:
            try:
                only = json.loads(columns)
            except ValueError as error:
                raise Problem("Invalid column selection") from error
            if not (isinstance(only, list) and all(isinstance(c, str) for c in only)):
                raise Problem("Invalid column selection")
        sample = Sample(method=method, rows=rows, seed=seed, filter=filter, search=search, order=order_values)
        return Encoded(
            engine.preview(
                worktree,
                environment,
                node,
                port,
                limit,
                offset,
                sample,
                partition.context,
                only,
            )
        )

    @api.get(
        "/api/worktrees/{worktree}/statistics/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def statistics(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
        port: str = "result",
    ) -> Encoded:
        return Encoded(engine.statistics(worktree, environment, node, port, partition.context))

    @api.post(
        "/api/worktrees/{worktree}/statistics/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def compute_statistics(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
        port: str = "result",
    ) -> Encoded:
        return Encoded(engine.compute_statistics(worktree, environment, node, port, partition.context))

    @api.delete(
        "/api/worktrees/{worktree}/statistics/{node}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def cancel_statistics(
        worktree: str,
        node: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
        port: str = "result",
    ) -> Record:
        return engine.cancel_statistics(worktree, environment, node, port, partition.context)

    @api.get(
        "/api/worktrees/{worktree}/test-rows/{node}/{test}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def test_rows(
        worktree: str,
        node: str,
        test: str,
        environment: str,
        partition: Annotated[PartitionQuery, Depends()],
        limit: int = 100,
        offset: int = 0,
    ) -> Encoded:
        return Encoded(
            engine.test_rows(
                worktree,
                environment,
                node,
                test,
                limit,
                offset,
                partition.context,
            )
        )

    @api.get(
        "/api/worktrees/{worktree}/generations/{identity}",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def generation(worktree: str, identity: str, environment: str) -> Record:
        return {"valid": engine.generation_valid(worktree, environment, identity)}

    @api.post(
        "/api/worktrees/{worktree}/lineage",
        response_model=lineage_models.CellExplanation,
        dependencies=[Depends(worktree_role("reader"))],
    )
    async def explain(worktree: str, data: schemas.Explain, request: Request) -> Encoded:
        def explanation(canceled):
            return Encoded(
                services.lineage.explain(
                    worktree,
                    data.environment,
                    data.dataset,
                    data.row,
                    data.column,
                    data.offset,
                    data.group,
                    data.context,
                    partition_context=data.partition_context,
                    page_size=data.page_size,
                    operand=data.operand,
                    canceled=canceled,
                )
            )

        return await unless_abandoned(request, explanation, abandon(worktree, data.environment))

    return api
