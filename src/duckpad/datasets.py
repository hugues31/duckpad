"""Materialized results and the per-worktree, per-environment DuckDB contexts that own them."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from .types import Connections, Files, LineageRequest, Record, SQLDatabase
from .util import now


def settled_event() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


@dataclass
class Dataset:
    id: str
    node: str
    port: str
    columns: list[dict[str, str]]
    count: int
    run: str
    query: str
    bindings: Record
    dependencies: dict[str, str]
    fingerprint: str
    storage: str
    bound_values: Record = field(default_factory=dict)
    value_stale: bool = False
    source_columns: list[dict[str, str]] = field(default_factory=list)
    source: bool = False
    opaque_python: bool = False
    historical: bool = False
    status: str = "valid"
    created: str = field(default_factory=now)
    column_map: dict[str, str] = field(default_factory=dict)
    witnesses: Record = field(default_factory=dict)
    groups: Record = field(default_factory=dict)
    # SQL over the operand generations retained while executing a composed set query.
    set_query: str | None = None
    # Exclusive upper bound on rowids of a sparse view used inside a composed set.
    row_span: int | None = None
    # First right-hand output row of an insertion-ordered, full-input UNION ALL.
    append_boundary: int | None = None
    # Placeholder -> project variable, for the bindings that hold a variable's value.
    labels: dict[str, str] = field(default_factory=dict)
    # Seconds the run spent computing this output.
    duration: float | None = None
    # Column statistics computed on request; released with the result generation.
    statistics: Record | None = None
    disk: bool = False
    partition: Record | None = None
    origins: list[Record] = field(default_factory=list)
    artifact_id: str | None = None
    partition_context: Record | None = None
    incomplete: Record | None = None
    # Native pivot schema. Dynamic categories are stored in order; explicit labels live in the SQL.
    pivot_labels: list[str] | None = None
    # Per output, physical columns holding individual draws; None denotes the public cell.
    volatile_values: list[list[str | None]] = field(default_factory=list)
    # Output position -> UTINYINT holding the original WHEN or ELSE index.
    volatile_branches: dict[str, str] = field(default_factory=dict)

    @property
    def table(self) -> str:
        """The public view of the rows, named after the result generation."""
        return self.id

    @property
    def relation(self) -> str:
        """The physical table holding the rows, including hidden lineage columns."""
        return self.storage

    def stored(self, column: str) -> str:
        """The physical name of a public column; user columns named rowid are renamed."""
        return self.column_map.get(column, column)

    def public(self) -> Record:
        return (
            {
                key: getattr(self, key)
                for key in ("id", "node", "port", "columns", "count", "run", "status", "created")
            }
            | ({"partition_context": self.partition_context} if self.partition_context else {})
            | ({"incomplete": self.incomplete} if self.incomplete else {})
        )


@dataclass
class Context:
    worktree: str
    environment: str
    db: SQLDatabase | None
    extensions: list[Record] = field(default_factory=list)
    # The SQL resources its database started with.
    resources: Record = field(default_factory=dict)
    # The connections an isolated worker attached, with their secrets; kept in memory only.
    connections: Connections = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)
    # The errors of the connections its worker could not set up, which block the nodes using them.
    connection_errors: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, dict[str, Dataset]] = field(default_factory=dict)
    datasets: dict[str, Dataset] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    node_status: dict[str, str] = field(default_factory=dict)
    result_runs: dict[str, str] = field(default_factory=dict)
    retained_values: Record = field(default_factory=dict)
    value_attempts: Record = field(default_factory=dict)
    partition_cache: dict[str, str] = field(default_factory=dict)
    partition_artifacts: bool = False
    # The pyproject.toml and uv.lock this worker was prepared from; SQL-only runs keep them.
    python_files: Files | None = None
    lineage: dict[str, LineageRequest] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)
    trace_lock: threading.RLock = field(default_factory=threading.RLock)
    # Cleared while a run moves the results to a new worker, outside the lock.
    moved: threading.Event = field(default_factory=settled_event)
