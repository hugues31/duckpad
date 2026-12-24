"""Published dataset HTTP routes: reading them from the catalog, and publishing outputs."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .. import schemas
from ..artifacts import CHUNK_SIZE, MEDIA_TYPES
from ..published_datasets import MAX_ROWS
from ..types import Record
from .context import Context
from .http import Encoded
from .security import project_role, signed_in, worktree_role


def router(ctx: Context) -> APIRouter:
    api = APIRouter()
    datasets, semantics = ctx.services.engine.published_datasets, ctx.services.engine.semantics
    questions = ctx.services.engine.questions

    # Reading: any signed-in account asks, and the service answers 404 for what it may not see.

    @api.get("/api/published-datasets", response_model=None, dependencies=[Depends(signed_in)])
    def list_datasets(request: Request, q: Annotated[str, Query(max_length=200)] = "") -> Encoded:
        return Encoded(datasets.listing(request.state.user, q))

    @api.get("/api/published-datasets/{dataset}", response_model=None, dependencies=[Depends(signed_in)])
    def get_dataset(dataset: str, request: Request) -> Encoded:
        user = request.state.user
        return Encoded(datasets.view(user, datasets.get(user, dataset)))

    @api.get("/api/published-datasets/{dataset}/rows", response_model=None, dependencies=[Depends(signed_in)])
    def dataset_rows(
        dataset: str,
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_ROWS)] = 100,
    ) -> Encoded:
        return Encoded(datasets.rows(request.state.user, dataset, offset, limit))

    @api.get(
        "/api/published-datasets/{dataset}/export", response_model=None, dependencies=[Depends(signed_in)]
    )
    def export_dataset(
        dataset: str, request: Request, format: Literal["csv", "parquet"] = "csv"
    ) -> StreamingResponse:
        opened, stream = datasets.export(request.state.user, dataset, format)

        def chunks() -> Iterator[bytes]:
            try:
                while chunk := stream.read(CHUNK_SIZE):
                    yield chunk
            finally:
                opened.close()

        size = stream.seek(0, 2)
        stream.seek(0)
        return StreamingResponse(
            chunks(),
            media_type=MEDIA_TYPES[format],
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{dataset}.{format}', safe='')}",
                "Content-Length": str(size),
            },
            background=BackgroundTask(opened.close),
        )

    @api.get(
        "/api/published-datasets/{dataset}/question", response_model=None, dependencies=[Depends(signed_in)]
    )
    def answer_question(
        dataset: str, request: Request, text: Annotated[str, Query(min_length=1, max_length=500)]
    ) -> Encoded:
        """The answer of a verified question on the current data, without a model."""
        return Encoded(questions.answer(request.state.user, dataset, text))

    # Changing a dataset takes a role in its project, which the service checks.

    @api.post(
        "/api/published-datasets/{dataset}/questions", response_model=None, dependencies=[Depends(signed_in)]
    )
    def verify_question(dataset: str, data: schemas.NewVerifiedQuestion, request: Request) -> Encoded:
        return Encoded(questions.verify(request.state.user, dataset, data))

    @api.patch("/api/published-datasets/{dataset}", response_model=None, dependencies=[Depends(signed_in)])
    def update_dataset(dataset: str, data: schemas.PublishedDatasetChanges, request: Request) -> Encoded:
        return Encoded(datasets.update(request.state.user, dataset, data))

    @api.delete("/api/published-datasets/{dataset}", response_model=None, dependencies=[Depends(signed_in)])
    def unpublish_dataset(dataset: str, request: Request) -> Record:
        datasets.unpublish(request.state.user, dataset)
        return {"ok": True}

    # Publishing, from the project

    @api.get(
        "/api/projects/{project}/published-datasets",
        response_model=None,
        dependencies=[Depends(project_role("reader"))],
    )
    def project_datasets(project: str) -> list[Record]:
        return datasets.of_project(project)

    @api.post(
        "/api/projects/{project}/published-datasets",
        response_model=None,
        status_code=201,
        dependencies=[Depends(project_role("editor"))],
    )
    def publish_dataset(project: str, data: schemas.NewPublishedDataset, request: Request) -> Encoded:
        return Encoded(datasets.publish(request.state.user, project, data), status_code=201)

    @api.get(
        "/api/worktrees/{worktree}/published-datasets",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def replaced_datasets(
        worktree: str, environment: str, node: str | None = None, ancestors: bool = False
    ) -> list[Record]:
        """The datasets that a run of this scope would replace."""
        return datasets.replaced(worktree, environment, node, ancestors)

    @api.get(
        "/api/worktrees/{worktree}/publication",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def publication(worktree: str, node: str, request: Request, port: str = "result") -> Encoded:
        return Encoded(datasets.proposal(request.state.user, worktree, node, port))

    # What a dataset means: the definitions are project files, saved like any other

    @api.get(
        "/api/worktrees/{worktree}/semantics",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def dataset_semantics(worktree: str, node: str, request: Request, port: str = "result") -> Encoded:
        """The columns that definitions can use, their problems, and what the flow suggests."""
        return Encoded(semantics.editor(request.state.user, worktree, node, port))

    @api.post(
        "/api/worktrees/{worktree}/semantics/measure",
        response_model=None,
        dependencies=[Depends(worktree_role("editor"))],
    )
    def check_measure(worktree: str, data: schemas.MeasureCheck, request: Request) -> Encoded:
        return Encoded(semantics.check_measure(request.state.user, worktree, **data.model_dump()))

    @api.post(
        "/api/worktrees/{worktree}/semantics/relationship",
        response_model=None,
        dependencies=[Depends(worktree_role("reader"))],
    )
    def check_relationship(worktree: str, data: schemas.RelationshipCheck, request: Request) -> Encoded:
        """How many rows match on the copies; refused when a row would be counted several times."""
        return Encoded(semantics.check_relationship(request.state.user, worktree, **data.model_dump()))

    return api
