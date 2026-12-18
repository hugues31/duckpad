"""Previews of a node's code on samples of its retained inputs, and the columns of those inputs.

A preview computes rows to show and keeps nothing: it records no run, publishes no result, changes
no status and skips export, test and message blocks. Its relations are temporary tables of its
own cursor, which disappear with it.
"""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import duckdb

from ..catalog import Catalog, redact
from ..components import expand_for, missing_node
from ..datasets import Context, Dataset
from ..graph import connection_references, reachable
from ..node_code import code_path, find_node
from ..partition_results import PartitionResults
from ..projects import Projects
from ..sql_errors import SqlSourceError
from ..store import Store
from ..types import Connections, Record, RunToken, SQLCursor
from ..util import Problem, clean, qi, uid
from .contexts import ContextPool, interrupt
from .nodes import failure_message
from .samples import reading
from .statements import compile_node, row_count, statement_kind

# Rows read from each input; None reads every row.
SAMPLE_SIZES = (100, 1_000, 10_000)
DEFAULT_SAMPLE = 1_000
# Rows kept of an output that no later block of the node reads.
OUTPUT_ROWS = 10_000
# Rows returned for each output.
SHOWN_ROWS = 1_000


@dataclass
class Request:
    """A preview being computed, which a newer preview of the same node replaces."""

    cursor: SQLCursor | None = None
    replaced: threading.Event = field(default_factory=threading.Event)


@dataclass
class Located:
    """A node of the expanded flow, with the inputs a preview reads."""

    node: Record
    edges: list[Record]
    nodes: dict[str, Record]


def with_code(bundle: Record, full_node: str, code: str) -> Record:
    """A copy of the bundle where the node runs `code`: its own file or its shared template.

    A muted node runs it too, so the code being edited can be previewed before unmuting.
    """
    bundle = copy.deepcopy(bundle)
    node, parent = find_node(bundle, full_node)
    if node.get("component"):
        raise Problem("A component instance has no code; open the component to edit its nodes", 422)
    node.pop("muted", None)
    if node.get("template"):
        bundle["templates"][node["template"]] = code
    else:
        bundle.setdefault("node_sql", {})[code_path(node["id"], parent, node.get("language", "sql"))] = code
    return bundle


class DraftPreviews:
    def __init__(
        self,
        store: Store,
        projects: Projects,
        catalog: Catalog,
        pool: ContextPool,
        lock: threading.RLock,
        active: dict[str, RunToken],
    ) -> None:
        self.store, self.projects, self.catalog, self.pool = store, projects, catalog, pool
        # The engine lock and the active runs it guards.
        self.lock, self.active = lock, active
        self.requests: dict[tuple[str, ...], Request] = {}
        self.requests_lock = threading.Lock()
        self.partitions: PartitionResults | None = None

    def preview(
        self,
        worktree: str,
        environment: str,
        full_node: str,
        code: str | None = None,
        rows: int | None = DEFAULT_SAMPLE,
        requester: str = "",
    ) -> Record:
        """Compute a node's outputs from the first `rows` rows of each retained input.

        `code` replaces the node's saved code, or its template's, for this preview only.
        """
        if rows is not None and rows not in SAMPLE_SIZES:
            raise Problem("Choose a sample of 100, 1,000 or 10,000 rows, or every row", 422)
        self.catalog.environment(environment)
        self._require_idle(worktree)
        # Registered first: an older preview still starting its database must not replace this one.
        request = Request()
        key = (worktree, environment, full_node, requester)
        with self.requests_lock:
            previous = self.requests.get(key)
            self.requests[key] = request
        if previous:
            previous.replaced.set()
            if previous.cursor is not None:
                interrupt(previous.cursor)
        try:
            located = self._locate(worktree, environment, full_node, code)
            node = located.node
            self._previewable(node)
            context = self.pool.find(worktree, environment)
            inputs, missing = self._inputs(context, located)
            if missing:
                raise Problem(
                    "Run the ancestors of this node: "
                    + ", ".join(item["input"] for item in missing)
                    + (" has" if len(missing) == 1 else " have")
                    + " no results yet",
                    409,
                    {"code": "inputs_not_materialized", "missing": missing},
                )
            context = self._started(context, worktree, environment)
            secrets: list[str] = list(context.secrets)
            started = time.monotonic()
            with reading(context, inputs.values()) as cursor:
                request.cursor = cursor
                if request.replaced.is_set():
                    raise Problem("A newer preview of this node replaced this one", 409)
                # A run admitted meanwhile changes the inputs: it has priority.
                self._require_idle(worktree)
                try:
                    outputs, skipped = self._compute(
                        cursor, context, worktree, environment, node, inputs, rows, secrets
                    )
                except Exception as error:
                    if request.replaced.is_set():
                        raise Problem("A newer preview of this node replaced this one", 409) from None
                    if isinstance(error, duckdb.Error):
                        # A stopped worker or interrupted setup; a timeout is reported by `reading`.
                        raise Problem(redact(str(error), secrets), 422, {"code": "preview_failed"}) from None
                    raise
        finally:
            with self.requests_lock:
                if self.requests.get(key) is request:
                    del self.requests[key]
        return {
            "node": full_node,
            "environment": environment,
            "rows": rows,
            "inputs": [
                {
                    "input": port,
                    "node": dataset.node,
                    "port": dataset.port,
                    "status": dataset.status,
                    "count": dataset.count,
                    "sampled": dataset.count if rows is None else min(rows, dataset.count),
                }
                for port, dataset in inputs.items()
            ],
            "outputs": outputs,
            "skipped": skipped,
            "duration": time.monotonic() - started,
        }

    def input_columns(
        self, worktree: str, environment: str, full_node: str, partition_context: Record | None = None
    ) -> Record:
        """The columns of each input of a node: from its retained result, or described from the
        code of upstream nodes when they have no result yet."""
        self.catalog.environment(environment)
        located = self._locate(worktree, environment, full_node, component_inputs=True)
        context = self.pool.find(worktree, environment)
        edges = {e["target_handle"]: e for e in located.edges if e["target"] == full_node}
        entries: dict[str, Record] = {}
        described: dict[str, Record] = {}
        for port in located.node["parsed"]["inputs"]:
            edge = edges.get(port)
            if edge is None:
                entries[port] = {"input": port, "columns": None, "origin": None, "reason": "not_connected"}
                continue
            if partition_context and self.partitions:
                try:
                    loaded = self.partitions.load(
                        worktree, environment, edge["source"], edge["source_handle"], partition_context
                    )
                    dataset = (
                        loaded[1]
                        if loaded
                        else self._retained(context, edge["source"], edge["source_handle"])
                    )
                except Problem:
                    # A failed or evicted partition must not hide healthy sibling inputs.
                    dataset = None
            else:
                dataset = self._retained(context, edge["source"], edge["source_handle"])
            entry = {"input": port, "node": edge["source"], "port": edge["source_handle"]}
            if dataset is not None:
                entries[port] = {
                    **entry,
                    "columns": dataset.columns,
                    "origin": "result",
                    "status": dataset.status,
                }
            else:
                entries[port] = {**entry, "columns": None, "origin": None, "reason": "not_materialized"}
                described[port] = edge
        with self.lock:
            idle = worktree not in self.active
        if described and idle:
            # Reading columns never starts a database where reads do not open one.
            context = self.pool.get(worktree, environment)
            live = context.db is not None and not getattr(context.db, "closed", False)
            try:
                columns = self._describe(context, worktree, environment, located, described) if live else {}
            except Problem:
                columns = {}
            for port, value in columns.items():
                if value is not None:
                    entries[port].update(columns=value, origin="description", reason=None)
        return {"node": full_node, "environment": environment, "inputs": list(entries.values())}

    def _require_idle(self, worktree: str) -> None:
        with self.lock:
            token = self.active.get(worktree)
        if token:
            raise Problem(
                "Wait for the active run of this branch to finish before previewing",
                409,
                {"code": "run_active", "run": token["id"]},
            )

    def _locate(
        self,
        worktree: str,
        environment: str,
        full_node: str,
        code: str | None = None,
        *,
        component_inputs: bool = False,
    ) -> Located:
        snapshot = self.projects.snapshot(worktree)
        bundle = snapshot["bundle"]
        if bundle is None:
            raise Problem("Correct the project files before previewing", 422, snapshot["diagnostics"])
        if code is not None:
            bundle = with_code(bundle, full_node, code)
        nodes, edges, boundaries = expand_for(
            bundle, environment, computed=self.pool.computed(worktree, environment, bundle)
        )
        if full_node in boundaries and component_inputs:
            # Expansion connects directly to leaf inputs. Expose those same sources under
            # the component's public port names without changing the expanded graph.
            inputs = boundaries[full_node]["inputs"]
            incoming = {(edge["target"], edge["target_handle"]): edge for edge in edges}
            aliases = [
                {**incoming[tuple(target)], "target": full_node, "target_handle": port}
                for port, target in inputs.items()
                if tuple(target) in incoming
            ]
            return Located({"id": full_node, "parsed": {"inputs": list(inputs)}}, [*edges, *aliases], nodes)
        if full_node in boundaries:
            raise Problem("A component instance has no code; open the component to preview its nodes", 422)
        node = nodes.get(full_node)
        if node is None:
            raise missing_node(nodes, full_node)
        return Located(node, edges, nodes)

    @staticmethod
    def _previewable(node: Record) -> None:
        """Refuse a node whose preview would not compute what its run computes."""
        if node.get("language") == "python":
            raise Problem(
                "Previews run SQL nodes; run this Python node to see its output",
                422,
                {"code": "python_preview"},
            )
        if node.get("error"):
            raise Problem(node["error"], 422)
        if node.get("partitioned") or node.get("partition_collect_inputs"):
            raise Problem(
                "Previews do not read partitions yet; run this node to see its output",
                422,
                {"code": "partitioned_preview"},
            )

    @staticmethod
    def _retained(context: Context | None, node: str, port: str) -> Dataset | None:
        if context is None or context.db is None or getattr(context.db, "closed", False):
            return None
        with context.lock:
            return context.outputs.get(node, {}).get(port)

    def _inputs(self, context: Context | None, located: Located) -> tuple[dict[str, Dataset], list[Record]]:
        """The retained result read by each input port, and the inputs without one."""
        node = located.node
        edges = {e["target_handle"]: e for e in located.edges if e["target"] == node["id"]}
        inputs: dict[str, Dataset] = {}
        missing = []
        for port in node["parsed"]["inputs"]:
            edge = edges.get(port)
            if edge is None:
                raise Problem(f"Connect input {port} before previewing", 422)
            dataset = self._retained(context, edge["source"], edge["source_handle"])
            if dataset is None:
                missing.append({"input": port, "node": edge["source"], "port": edge["source_handle"]})
            else:
                inputs[port] = dataset
        return inputs, missing

    def _started(self, context: Context | None, worktree: str, environment: str) -> Context:
        """The context's database, started when the branch has none yet in this environment.

        A live context is never replaced here: only a run may restart it with new settings.
        """
        return self.pool.ensure_started(worktree, environment)

    def _connections(
        self, cursor: SQLCursor, context: Context, node: Record, secrets: list[str], setup: bool = True
    ) -> Connections:
        """The connections a node reads, set up the way a run sets them up.

        An attached database is used as it is: setting it up again would detach it from the
        run that may be reading it. Without `setup`, a connection that is not attached fails.
        """
        captured = self.pool.connections.for_context(
            context, connection_references(node), secrets, require_attached=True
        )
        for reference, connection in captured.items():
            try:
                self.pool.connections.prepare(
                    cursor, {reference: connection}, secrets, reuse=True, setup=setup
                )
            except duckdb.Error as error:
                raise Problem(
                    f"Cannot set up connection {connection['name']}: {redact(str(error), secrets)}", 422
                ) from None
        return captured

    def _statements(
        self,
        cursor: SQLCursor,
        context: Context,
        worktree: str,
        environment: str,
        node: Record,
        relations: dict[str, str],
        columns: dict[str, list[dict[str, str]]],
        secrets: list[str],
        setup: bool = True,
    ) -> tuple[list[Record], list[Record]]:
        """Compile a node against temporary relations; return its statements and source locations."""
        captured = self._connections(cursor, context, node, secrets, setup)
        project = self.projects.get(worktree)["project"]
        statements = compile_node(
            node,
            relations,
            {port: uid("data_") for port in node["parsed"]["outputs"]},
            captured,
            self.store.paths.project_files(project, worktree, environment),
            columns,
        )
        return statements, [statement.pop("source_location") for statement in statements]

    def _compute(
        self,
        cursor: SQLCursor,
        context: Context,
        worktree: str,
        environment: str,
        node: Record,
        inputs: dict[str, Dataset],
        rows: int | None,
        secrets: list[str],
    ) -> tuple[list[Record], Record]:
        relations = {}
        for port, dataset in inputs.items():
            if rows is None:
                relations[port] = qi(dataset.table)
                continue
            # Copy the sample once, so that every reference of the input reads the same rows.
            relations[port] = qi(uid("data_"))
            try:
                cursor.execute(
                    f"CREATE TEMPORARY TABLE {relations[port]} AS "
                    f"SELECT * FROM {qi(dataset.table)} LIMIT {int(rows)}"
                )
            except duckdb.InterruptException:
                raise
            except duckdb.Error as error:
                raise Problem(f"Cannot read input {port}: {error}", 409) from None
        try:
            statements, locations = self._statements(
                cursor,
                context,
                worktree,
                environment,
                node,
                relations,
                {port: dataset.columns for port, dataset in inputs.items()},
                secrets,
            )
        except SqlSourceError as error:
            raise self._failure(error, node, secrets) from None
        except Problem as error:
            # Invalid parameters and data access are errors of the previewed code.
            if error.status != 400:
                raise
            raise Problem(redact(str(error), secrets), 422, {"code": "preview_failed"}) from None
        skipped = {"exports": 0, "tests": 0, "messages": 0}
        computed = []
        for statement, location in zip(statements, locations, strict=True):
            kind = statement_kind(statement)
            if kind != "output":
                skipped[kind] += 1
            else:
                computed.append((statement, location))
        outputs = []
        for index, (statement, location) in enumerate(computed):
            table = qi(statement["table"])
            # A later block reads this output whole, as in a run; others stop past the rows kept.
            read_later = any(statement["table"] in later["sql"] for later, _ in computed[index + 1 :])
            executed = f"CREATE TEMPORARY TABLE {table} AS SELECT * FROM ({statement['sql']}) AS preview" + (
                "" if read_later else f" LIMIT {OUTPUT_ROWS + 1}"
            )
            try:
                cursor.execute(executed, statement["bindings"])
                described = cursor.execute(f"DESCRIBE {table}").fetchall()
                count = row_count(cursor, statement["table"])
                shown = cursor.execute(f"SELECT * FROM {table} LIMIT {SHOWN_ROWS}").fetchall()
            except duckdb.InterruptException:
                raise
            except duckdb.Error as error:
                raise self._failure(SqlSourceError(error, location, executed), node, secrets) from None
            truncated = not read_later and count > OUTPUT_ROWS
            outputs.append(
                {
                    "port": statement["output"],
                    "columns": [{"name": c[0], "type": c[1]} for c in described],
                    "rows": clean(shown),
                    "count": OUTPUT_ROWS if truncated else count,
                    "truncated": truncated,
                }
            )
        return outputs, skipped

    @staticmethod
    def _failure(error: SqlSourceError, node: Record, secrets: list[str]) -> Problem:
        """A preview error, located in the code it previewed."""
        message = failure_message(error, node, secrets)
        diagnostic = {
            **error.diagnostic,
            "message": message,
            "executed_sql": redact(error.diagnostic["executed_sql"], secrets),
            "source": node["template_sql"],
        }
        return Problem(message, 422, {"code": "preview_failed", "diagnostic": diagnostic})

    def _describe(
        self,
        context: Context,
        worktree: str,
        environment: str,
        located: Located,
        wanted: dict[str, Record],
    ) -> dict[str, list[dict[str, str]] | None]:
        """Describe the outputs of upstream nodes without results, compiled down to retained
        results or sources. Their queries are planned and return no rows."""
        secrets: list[str] = list(context.secrets)
        # Expanded output -> relation holding its (empty) rows, or None when it cannot be described.
        relations: dict[tuple[str, str], tuple[str, list[dict[str, str]]] | None] = {}

        def relation(cursor: SQLCursor, source: str, port: str, seen: tuple[str, ...]) -> Any:
            key = (source, port)
            if key in relations:
                return relations[key]
            dataset = self._retained(context, source, port)
            if dataset is not None:
                relations[key] = (qi(dataset.table), dataset.columns)
                return relations[key]
            node = located.nodes.get(source)
            relations[key] = None
            if (
                node is None
                or source in seen
                or node.get("error")
                or node.get("language") == "python"
                or node.get("partitioned")
                or node.get("partition_collect_inputs")
            ):
                return None
            inputs, columns = {}, {}
            for edge in located.edges:
                if edge["target"] != source:
                    continue
                found = relation(cursor, edge["source"], edge["source_handle"], (*seen, source))
                if found is None:
                    return None
                inputs[edge["target_handle"]], columns[edge["target_handle"]] = found
            if set(inputs) != set(node["parsed"]["inputs"]):
                return None
            try:
                statements, _ = self._statements(
                    cursor, context, worktree, environment, node, inputs, columns, secrets, setup=False
                )
                for statement in statements:
                    if statement_kind(statement) != "output":
                        continue
                    table = qi(statement["table"])
                    cursor.execute(
                        f"CREATE TEMPORARY TABLE {table} AS SELECT * FROM ({statement['sql']}) AS preview LIMIT 0",
                        statement["bindings"],
                    )
                    described = [
                        {"name": c[0], "type": c[1]} for c in cursor.execute(f"DESCRIBE {table}").fetchall()
                    ]
                    relations[(source, statement["output"])] = (table, described)
            except (duckdb.Error, Problem):
                return None
            return relations.get(key)

        result: dict[str, list[dict[str, str]] | None] = {}
        # Runs that replace the upstream results stop this reader first.
        upstream = reachable({located.node["id"]}, located.edges, upstream=True)
        with context.lock:
            retained = [d for n in upstream for d in context.outputs.get(n, {}).values()]
        try:
            with reading(context, retained) as cursor:
                for port, edge in wanted.items():
                    found = relation(cursor, edge["source"], edge["source_handle"], ())
                    result[port] = found[1] if found else None
        except (duckdb.Error, Problem):
            return result
        return result
