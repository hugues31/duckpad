"""What clients read of a run: designed views, never the record a run keeps.

A run record holds what its execution and later explanations need again, such as copies of the
project definitions and the non-secret settings of each connection. These views keep what History,
the results Log and run progress show. Members see each connection by its name and family, as the
project settings show them; instance administrators also see its settings. Secrets are never in a
run record.

Optional details of a node or a run are absent when they do not apply: serialize the models with
`exclude_unset`, so that the builders below decide what is present.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .catalog import FAMILIES
from .partitions import DEFAULT_EXECUTION
from .types import Record

RunStatus = Literal[
    "preparing", "running", "canceling", "success", "partial_failure", "failed", "canceled", "interrupted"
]
# `not_started` only describes a partition key that a stopped or canceled run never admitted.
NodeStatus = Literal[
    "pending", "running", "success", "failed", "blocked", "canceled", "interrupted", "not_started"
]
# What became of a node's write outside Duckpad, such as an export.
ExternalOutcome = Literal["completed", "failed", "partial_or_unknown", "unknown"]


class Requester(BaseModel):
    """The account behind a run, and the API token it used; `service` marks service accounts."""

    id: str
    username: str
    token_name: str | None
    service: bool


class Reviewer(BaseModel):
    id: str
    username: str


class Approval(BaseModel):
    """The agent's request behind a run, and the person who approved it."""

    id: str
    reviewer: Reviewer


class ScenarioOrigin(BaseModel):
    slug: str
    name: str
    run: str


class JobOrigin(BaseModel):
    """The Job a run belongs to, as it was at launch, and the scenario run that launched it."""

    slug: str
    name: str
    tag: str | None
    branch: str | None
    commit: str
    scenario: ScenarioOrigin | None = None


class ExternalTrigger(BaseModel):
    """What an API client or a scenario declared as the cause of a Job run."""

    source: str
    reference: str | None


class NamePart(BaseModel):
    """A part of a node's display name; a part named by its template is translated by the interface."""

    label: str
    template: str | None = None


class ErrorDetail(BaseModel):
    """The stable code of an error, its parameters beside it (docs/ARCHITECTURE.md#error-codes)."""

    model_config = ConfigDict(extra="allow")
    code: str


class RunSummary(BaseModel):
    """A run as lists show it: who ran what, where and how it ended."""

    id: str
    project: str
    worktree: str
    branch: str
    environment: str
    commit: str
    tag: str | None
    # The node whose subtree ran, or None for the whole project.
    scope: str | None
    scope_name: list[NamePart]
    # Only the upstream nodes of `scope` ran, for its preview.
    ancestors: bool
    trigger: Literal["manual", "job"]
    external_trigger: ExternalTrigger | None
    entry_point: Literal["ui", "api", "assistant"]
    status: RunStatus
    started: str
    finished: str | None
    duration: float | None
    # Why the run stopped before or between its nodes.
    error: str | None
    error_detail: ErrorDetail | None
    warning_count: int
    # How many nodes kept a valid result instead of running.
    kept_results: int
    requester: Requester | None
    approval: Approval | None
    job: JobOrigin | None


class ResultOrigin(BaseModel):
    kind: str
    block: int | str | None = None
    name: str | None = None


class ExecutionResult(BaseModel):
    """A message or a data-test outcome, with secrets redacted."""

    level: Literal["info", "warning", "error"]
    message: str
    origin: ResultOrigin
    output: str | None = None
    status: Literal["ok", "warning", "error"] | None = None
    # Failing rows of a test.
    observed: int | None = None
    # A summary of the messages beyond the stored limit.
    omitted: int | None = None
    counts: dict[str, int] | None = None


class KeptResult(BaseModel):
    """The run that computed a kept result, or the keys of a partitioned node, each with its own."""

    run: str | None = None
    created: str | None = None
    partitions: int | None = None
    # Seconds the node took when it ran, kept for estimates.
    duration: float | None = None


class DatasetUpdate(BaseModel):
    """What became of the copy of a published dataset that reads one of the node's outputs."""

    id: str
    name: str
    status: Literal["updated", "unchanged", "failed"]
    error: str | None = None
    error_detail: ErrorDetail | None = None


class NodeRun(BaseModel):
    """What a run did with one node."""

    label: str
    status: NodeStatus
    # The node ran as a passthrough, without its code.
    muted: bool = False
    partitioned: bool = False
    kept: KeptResult | None = None
    # Seconds the node took at its previous successful run in this branch and environment.
    estimated_duration: float | None = None
    started: str | None = None
    finished: str | None = None
    duration: float | None = None
    error: str | None = None
    error_detail: ErrorDetail | None = None
    results: list[ExecutionResult] = []
    published_datasets: list[DatasetUpdate] = []
    external_outcome: ExternalOutcome | None = None
    # Parameter -> the variable bound to it.
    variables: dict[str, str] = {}
    # Parameter -> the variables its expression references.
    references: dict[str, list[str]] = {}


class PartitionKey(BaseModel):
    type: str
    value: str | int | float | bool


class PartitionExecution(BaseModel):
    parallelism: int
    on_error: Literal["stop", "continue"]


class PartitionSelection(BaseModel):
    """The keys a partitioned launch computes: all, those failed or missing, or the listed `keys`."""

    mode: Literal["all", "failed", "missing", "selected"]
    keys: list[PartitionKey] | None = None


class RunPartitions(BaseModel):
    """Progress over the keys of a partitioned run."""

    phase: Literal["values", "consumers", "finished", "failed"]
    manifest: str | None = None
    started: str | None = None
    total: int
    selected: int
    completed: int
    failed: int
    not_started: int
    # The keys running now, by partition identifier and by key.
    active: list[str] = []
    active_keys: list[PartitionKey] = []
    execution: PartitionExecution


class PreparationStage(BaseModel):
    """One resolver or installer operation of the run's Python environment."""

    operation: str
    state: Literal["unprepared", "resolving", "locked", "installing", "ready", "error", "canceled"]
    stage: Literal["waiting", "runtime", "resolving", "installing", "sdk", "cached"] | None = None
    elapsed_seconds: float | None = None
    error: str | None = None
    log: str = ""
    log_truncated: bool = False


class RunConnection(BaseModel):
    """A connection the run used. `settings`, its non-secret values, only for instance administrators."""

    name: str
    family: Literal["database", "storage"] | None
    settings: dict[str, Any] | None = None


class Run(RunSummary):
    """A run with its nodes, variables and the connections it used."""

    phase: Literal["values", "consumers", "publishing"] | None
    # Name -> type and value of each variable the run used, as `/variables/scope` describes them.
    variables: dict[str, dict[str, Any]]
    partitions: RunPartitions | None
    # The keys the launch selected; null when it selected none, so every key.
    partition_selection: PartitionSelection | None
    preparation: list[PreparationStage]
    nodes: dict[str, NodeRun]
    connections: dict[str, RunConnection]


class NodeInput(BaseModel):
    """An output the node read, with the rows it held then."""

    node: str
    port: str
    count: int


class NodeOutput(BaseModel):
    count: int
    column_count: int
    created: str
    # Seconds its statement took; absent for a kept result.
    duration: float | None = None


class Statement(BaseModel):
    """A statement the run executed, as `/compile` describes it, with secrets masked."""

    output: str | None = None
    sql: str
    bindings: dict[str, Any] = {}
    materialization_sql: list[str] | None = None
    variables: list[dict[str, Any]] | None = None
    test_name: str | None = None
    test_severity: Literal["warning", "error"] | None = None
    message_block: int | None = None
    message_output: str | None = None


class NodeDetail(NodeRun):
    """Everything the Log tab shows of one node in one run."""

    inputs: list[NodeInput] = []
    outputs: dict[str, NodeOutput] = {}
    statements: list[Statement] = []
    # The run kept a copy of a file the node wrote, to download.
    artifact: bool = False


class RunNode(BaseModel):
    """One node of a run, with the run it belongs to."""

    run: RunSummary
    node: NodeDetail


class RunDefinitions(BaseModel):
    """The project definitions a run executed, named as in the project bundle."""

    flow: dict[str, Any]
    templates: dict[str, str]
    node_sql: dict[str, str]
    components: dict[str, dict[str, Any]]


NODE_FIELDS = (
    "label",
    "status",
    "muted",
    "partitioned",
    "kept",
    "estimated_duration",
    "started",
    "finished",
    "duration",
    "error",
    "error_detail",
    "results",
    "published_datasets",
    "external_outcome",
    "variables",
    "references",
)
PARTITION_FIELDS = (
    "phase",
    "manifest",
    "started",
    "total",
    "selected",
    "completed",
    "failed",
    "not_started",
    "active",
)
PREPARATION_FIELDS = ("operation", "state", "stage", "elapsed_seconds", "error", "log", "log_truncated")
STATEMENT_FIELDS = (
    "output",
    "sql",
    "bindings",
    "materialization_sql",
    "variables",
    "test_name",
    "test_severity",
    "message_block",
    "message_output",
)


def picked(record: Record, fields: tuple[str, ...]) -> Record:
    return {key: record[key] for key in fields if key in record}


def run_summary(record: Record) -> Record:
    """Fields a list of runs shows; records of earlier releases lack some of them."""
    requester, approval, job = record.get("requester"), record.get("approval"), record.get("job")
    trigger = record.get("external_trigger")
    return {
        "id": record["id"],
        "project": record["project"],
        "worktree": record["worktree"],
        "branch": record.get("branch", ""),
        "environment": record["environment"],
        "commit": record.get("commit", ""),
        "tag": record.get("tag"),
        "scope": record.get("scope"),
        "scope_name": record.get("scope_name", []),
        "ancestors": bool(record.get("ancestors")),
        "trigger": record.get("trigger", "manual"),
        "external_trigger": {"source": trigger["source"], "reference": trigger.get("reference")}
        if trigger
        else None,
        "entry_point": record.get("entry_point", "ui"),
        "status": record["status"],
        "started": record["started"],
        "finished": record.get("finished"),
        "duration": record.get("duration"),
        "error": record.get("error"),
        "error_detail": record.get("error_detail"),
        "warning_count": record.get("warning_count", 0),
        "kept_results": record.get("kept_results", 0),
        "requester": {
            "id": requester["id"],
            "username": requester["username"],
            "token_name": requester.get("token_name"),
            "service": bool(requester.get("service")),
        }
        if requester
        else None,
        "approval": {"id": approval["id"], "reviewer": picked(approval["reviewer"], ("id", "username"))}
        if approval
        else None,
        "job": {
            **{key: job.get(key) for key in ("slug", "name", "tag", "branch", "commit")},
            **({"scenario": picked(job["scenario"], ("slug", "name", "run"))} if job.get("scenario") else {}),
        }
        if job
        else None,
    }


def node_run(state: Record) -> Record:
    return picked(state, NODE_FIELDS)


def partitions_view(summary: Record | None) -> Record | None:
    if not summary:
        return None
    return {
        **picked(summary, PARTITION_FIELDS),
        "active_keys": [picked(key, ("type", "value")) for key in summary.get("active_keys", [])],
        "execution": {**DEFAULT_EXECUTION, **picked(summary["execution"], ("parallelism", "on_error"))},
    }


def selection_view(selection: Record | None) -> Record | None:
    if not selection:
        return None
    keys = selection.get("keys")
    return {
        "mode": selection["mode"],
        **({"keys": [picked(key, ("type", "value")) for key in keys]} if keys is not None else {}),
    }


def connection_view(captured: Record, admin: bool) -> Record:
    family = (captured.get("definition") or {}).get("family")
    return {
        "name": captured["name"],
        "family": family if family in FAMILIES else None,
        **({"settings": captured.get("settings", {})} if admin else {}),
    }


def run_view(record: Record, *, admin: bool) -> Record:
    """A run as History, Jobs and the assistant's run cards show it."""
    return {
        **progress_view(record),
        "connections": {
            reference: connection_view(captured, admin)
            for reference, captured in record.get("connections", {}).items()
        },
    }


def progress_view(record: Record) -> Record:
    """A run without its connections: what the polled statuses carry of the active run."""
    return {
        **run_summary(record),
        "phase": record.get("phase"),
        "variables": record.get("variables", {}),
        "partitions": partitions_view(record.get("partitions")),
        "partition_selection": selection_view(record.get("partition_selection")),
        "preparation": [picked(stage, PREPARATION_FIELDS) for stage in record.get("preparation", [])],
        "nodes": {key: node_run(state) for key, state in record.get("nodes", {}).items()},
    }


def node_detail(record: Record, state: Record) -> Record:
    """One node's Log: its run, the rows it read and wrote, and the statements it executed."""
    return {
        "run": run_summary(record),
        "node": {
            **node_run(state),
            # Partition attempts keep, under `inputs`, the input generations their validity compares.
            **({"inputs": state["inputs"]} if isinstance(state.get("inputs"), list) else {}),
            "outputs": {
                port: {
                    "count": output["count"],
                    "column_count": len(output.get("columns", [])),
                    "created": output["created"],
                    **({"duration": output["duration"]} if "duration" in output else {}),
                }
                for port, output in state.get("outputs", {}).items()
            },
            "statements": [picked(statement, STATEMENT_FIELDS) for statement in state.get("statements", [])],
            "artifact": bool(state.get("artifact")),
        },
    }


def run_definitions(record: Record) -> Record:
    return {
        "flow": record.get("flow", {}),
        "templates": record.get("definitions", {}),
        "node_sql": record.get("node_sql", {}),
        "components": record.get("components", {}),
    }
