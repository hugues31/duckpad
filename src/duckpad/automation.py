"""Versioned automation contract, independent of the interface's internal routes.

Every response has an explicit model: the OpenAPI description at `/api/v1/openapi.json` holds no
free-form object, and `tests/fixtures/contracts/automation_openapi.json` freezes it.
"""

import asyncio
import time
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.openapi.utils import get_openapi
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from . import schemas
from .api.deps import requester
from .execution.journal import UNFINISHED_RUN_STATUSES
from .partition_storage import PartitionStorage, run_manifest
from .scenarios import ACTIVE as ACTIVE_SCENARIO_RUN_STATUSES
from .types import Record
from .util import Problem

# How often a waiting read checks a run's status; the full run is read once, at the end.
WAIT_POLL = 0.1

# A variable or launch value: text and dates are strings, numbers are JSON numbers.
VariableValue = (
    StrictStr | StrictBool | StrictInt | StrictFloat | list[StrictStr] | list[StrictInt | StrictFloat]
)


class Trigger(BaseModel):
    """What the caller declares about a launch, such as the scheduler task that asked for it."""

    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=128)
    reference: str | None = Field(default=None, max_length=2048)


class LaunchRequest(schemas.PartitionLaunch):
    model_config = ConfigDict(extra="forbid")
    trigger: Trigger | None = None


class WebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Values of the scenario's launch values; other names are refused.
    parameters: dict[str, VariableValue] = Field(default_factory=dict, max_length=20)


class ScenarioLaunchRequest(WebhookRequest):
    trigger: Trigger | None = None


class Requester(BaseModel):
    id: str
    username: str
    token_name: str | None = None


class NodeCounts(BaseModel):
    total: int
    success: int
    failed: int
    running: int
    pending: int
    blocked: int
    canceled: int
    interrupted: int


class RunPartitions(BaseModel):
    """Progress of the partition keys a run selected."""

    phase: Literal["values", "consumers", "finished", "failed"]
    total: int = Field(description="Keys in the partition list")
    selected: int = Field(description="Keys this run executes")
    completed: int
    failed: int
    not_started: int
    reason: str | None = Field(default=None, description="Why no key ran")
    error: str | None = Field(default=None, description="Why the partition list could not be calculated")


class ValueSource(BaseModel):
    node: str
    port: str | None = None
    column: str


class RunVariable(BaseModel):
    """A variable the run's nodes used: its value and where it comes from, or why it has none."""

    model_config = ConfigDict(populate_by_name=True)
    type: str | None = Field(description="Declared type; null for an undeclared variable")
    value: VariableValue | None = None
    source: Literal["environment", "default", "launch", "node"] | None = None
    error: str | None = None
    # Computed variables only.
    from_: ValueSource | None = Field(default=None, alias="from")
    state: Literal["ready", "pending", "unavailable"] | None = None
    code: str | None = None
    resolution: Literal["calculated", "retained"] | None = None
    producer_run: str | None = None
    producer_commit: str | None = None


class RunLinks(BaseModel):
    self: str
    log: str
    cancel: str


class Run(BaseModel):
    id: str
    job: str
    status: Literal[
        "preparing", "running", "canceling", "success", "failed", "partial_failure", "canceled", "interrupted"
    ]
    tag: str | None
    commit: str
    environment: str
    started: str
    finished: str | None
    nodes: NodeCounts
    variables: dict[str, RunVariable]
    partitions: RunPartitions | None
    trigger: Trigger | None
    requester: Requester
    links: RunLinks


class TagTarget(BaseModel):
    kind: Literal["tag"]
    tag: str
    commit: str


class BranchTarget(BaseModel):
    kind: Literal["branch"]
    branch: str


class Job(BaseModel):
    slug: str
    name: str
    description: str
    project: str
    target: TagTarget | BranchTarget
    environment: str
    scope: str | None
    last_run: Run | None


class PartitionNode(BaseModel):
    """A partitioned node's attempt for one key in this run."""

    status: Literal[
        "not_started", "pending", "running", "success", "failed", "blocked", "canceled", "interrupted"
    ]
    validity: Literal["valid", "stale", "missing", "failed"]
    rows: int | None
    duration: float | None
    error: str | None
    skipped: bool = Field(description="An export already written for this key and computation")


class PartitionEntry(BaseModel):
    partition_id: str
    key: schemas.PartitionKey
    attributes: dict[str, schemas.PartitionKey]
    validity: Literal["valid", "stale", "missing", "failed"]
    nodes: dict[str, PartitionNode]


class PartitionPage(BaseModel):
    total: int
    entries: list[PartitionEntry]
    next_cursor: str | None


class ManualTrigger(BaseModel):
    """Launched from the interface."""

    source: Literal["manual"]


class ApiTrigger(BaseModel):
    """Launched through `POST /api/v1/scenarios/{scenario}/runs`."""

    source: Literal["api"]
    client: str | None = Field(description="The `source` of the launch's trigger, such as airflow")
    reference: str | None


class WebhookTrigger(BaseModel):
    source: Literal["webhook"]
    delivery: str = Field(description="The `Webhook-Id` of the delivery")


class ScheduleTrigger(BaseModel):
    source: Literal["schedule"]
    cron: str
    timezone: str
    occurrence: str
    missed: int | None = Field(default=None, description="Occurrences skipped while Duckpad was stopped")


ScenarioTrigger = Annotated[
    ManualTrigger | ApiTrigger | WebhookTrigger | ScheduleTrigger, Field(discriminator="source")
]


class ScenarioStepRun(BaseModel):
    job: str
    status: Literal[
        "pending",
        "running",
        "skipped",
        "refused",
        "success",
        "failed",
        "partial_failure",
        "canceled",
        "interrupted",
    ]
    run: str | None = Field(description="The step's Job run: follow it at /api/v1/runs/{run}")
    error: str | None


class ScenarioRunLinks(BaseModel):
    self: str
    cancel: str


class ScenarioRun(BaseModel):
    id: str
    scenario: str
    status: Literal[
        "running", "canceling", "success", "failed", "canceled", "interrupted", "rejected", "missed"
    ]
    duplicate: bool = Field(description="This response replays the run that the same key admitted")
    trigger: ScenarioTrigger
    requester: Requester
    parameters: dict[str, VariableValue]
    started: str
    finished: str | None
    error: str | None
    steps: list[ScenarioStepRun]
    links: ScenarioRunLinks


class ScenarioStep(BaseModel):
    job: str
    run_if: Literal["success", "failure", "always"]


class LaunchParameter(BaseModel):
    name: str
    type: str


class ScenarioSchedule(BaseModel):
    cron: str
    timezone: str
    next: str | None


class Scenario(BaseModel):
    slug: str
    name: str
    description: str
    project: str
    enabled: bool
    webhook: bool
    steps: list[ScenarioStep]
    parameters: list[LaunchParameter] = Field(description="The launch values a run accepts")
    schedules: list[ScenarioSchedule]
    last_run: ScenarioRun | None


ErrorCode = Literal[
    "unauthenticated",
    "forbidden",
    "python_disabled",
    "not_found",
    "job_not_found",
    "run_not_found",
    "scenario_not_found",
    "scenario_run_not_found",
    "partition_not_found",
    "method_not_allowed",
    "job_busy",
    "scenario_busy",
    "scenario_disabled",
    "webhook_disabled",
    "target_unavailable",
    "request_too_large",
    "invalid_project",
    "invalid_request",
    "internal_error",
    "service_unavailable",
]
CODES = frozenset(get_args(ErrorCode))
STATUS_CODES = {
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    413: "request_too_large",
    503: "service_unavailable",
}


class ErrorIssue(BaseModel):
    """One reason why a request or a project version was refused."""

    message: str
    location: str | None = Field(default=None, description="The request field, such as body.trigger.source")
    file: str | None = Field(default=None, description="The project file")
    node: str | None = None


class ErrorDetail(BaseModel):
    code: ErrorCode
    run: str | None = Field(default=None, description="The active run, for job_busy and scenario_busy")
    errors: list[ErrorIssue] | None = Field(
        default=None, description="For invalid_request and invalid_project"
    )


class Error(BaseModel):
    error: str
    detail: ErrorDetail


def issues(errors):
    """Validation errors as ErrorIssue fields, whatever service raised them."""
    if not isinstance(errors, list):
        return None
    result = []
    for item in errors:
        if isinstance(item, dict) and item.get("message"):
            fields = ("message", "location", "file", "node")
            result.append({key: str(item[key]) for key in fields if item.get(key) is not None})
        elif isinstance(item, str):
            result.append({"message": item})
    return result or None


def problem(error):
    """The v1 detail of any error: a known code, with only the fields ErrorDetail documents."""
    detail = error.detail if isinstance(error.detail, dict) else {}
    code = detail.get("code")
    if code not in CODES:
        code = STATUS_CODES.get(error.status, "internal_error" if error.status >= 500 else "invalid_request")
    result = {"code": code}
    if isinstance(detail.get("run"), str):
        result["run"] = detail["run"]
    if found := issues(error.detail if isinstance(error.detail, list) else detail.get("errors")):
        result["errors"] = found
    return Problem(str(error), error.status, result)


def run_partitions(summary):
    if not summary:
        return None
    return {
        key: summary.get(key)
        for key in ("phase", "total", "selected", "completed", "failed", "not_started", "reason", "error")
    }


def public_run(run, statuses=None):
    """`statuses` lists the nodes' statuses when `run` is a summary without its nodes."""
    if statuses is None:
        statuses = [node["status"] for node in run["nodes"].values()]
    path = f"/api/v1/runs/{run['id']}"
    return {
        "id": run["id"],
        "job": run["job"]["slug"],
        "status": run["status"],
        "tag": run.get("tag"),
        "commit": run["commit"],
        "environment": run["environment"],
        "variables": run.get("variables", {}),
        "partitions": run_partitions(run.get("partitions")),
        "started": run["started"],
        "finished": run.get("finished"),
        "nodes": {
            "total": len(statuses),
            **{
                status: statuses.count(status)
                for status in (
                    "success",
                    "failed",
                    "running",
                    "pending",
                    "blocked",
                    "canceled",
                    "interrupted",
                )
            },
        },
        "trigger": run.get("external_trigger"),
        "requester": run["requester"],
        "links": {"self": path, "log": path + "/log", "cancel": path + "/cancel"},
    }


def run_log(run):
    """Render the persisted, secret-redacted snapshot; never include SQL or connection settings."""

    def line(value):
        # Keep client-controlled names and messages from forging new log lines or terminal escapes.
        return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in str(value))

    lines = [f"Run {line(run['id'])} | Job {line(run['job']['slug'])} | started {line(run['started'])}"]
    for key, node in run["nodes"].items():
        lines.append(f"Node {line(key)} ({line(node.get('label', key))}): {line(node['status'])}")
        if node.get("started"):
            lines.append(f"  started: {line(node['started'])}")
        for result in node.get("results", []):
            origin = result.get("origin", {})
            name = f" [{line(origin['name'])}]" if origin.get("name") else ""
            lines.append(f"  {line(result['level'])}{name}: {line(result['message'])}")
        if node.get("error"):
            lines.append(f"  error: {line(node['error'])}")
        if node.get("external_outcome"):
            # Outcomes are tokens such as partial_or_unknown; the log reads them as words.
            lines.append(f"  external outcome: {line(node['external_outcome'].replace('_', ' '))}")
        if node.get("finished"):
            lines.append(f"  finished: {line(node['finished'])}")
    if run.get("error"):
        lines.append(f"Error: {line(run['error'])}")
    lines.append(f"Outcome: {line(run['status'])}")
    if run.get("finished"):
        lines.append(f"Finished: {line(run['finished'])}")
    return "\n".join(lines) + "\n"


def public_scenario_run(run):
    path = f"/api/v1/scenario-runs/{run['id']}"
    return {
        **{key: run[key] for key in ("id", "scenario", "status", "trigger", "requester", "parameters")},
        "duplicate": bool(run.get("duplicate")),
        "started": run["started"],
        "finished": run.get("finished"),
        "error": run.get("error"),
        "steps": [
            {"job": step["job"], "status": step["status"], "run": step.get("run"), "error": step.get("error")}
            for step in run["steps"]
        ],
        "links": {"self": path, "cancel": path + "/cancel"},
    }


def public_partitions(page):
    """The documented fields of a partition page: keys, their validity and each node's attempt."""
    return {
        "total": page["total"],
        "next_cursor": page["next_cursor"],
        "entries": [
            {
                "partition_id": entry["partition_id"],
                "key": typed(entry["key"]),
                "attributes": {name: typed(value) for name, value in entry["attributes"].items()},
                "validity": entry["validity"],
                "nodes": {
                    node: {
                        key: state[key]
                        for key in ("status", "validity", "rows", "duration", "error", "skipped")
                    }
                    for node, state in entry["nodes"].items()
                },
            }
            for entry in page["entries"]
        ],
    }


def typed(value):
    return {"type": value["type"], "value": value["value"]}


def partition_problem(error):
    """A partition or manifest a run does not hold."""
    if error.status == 404:
        return Problem(str(error), 404, {"code": "partition_not_found"})
    return error


NOT_FOUND = {
    "job": ("Job not found", {"code": "job_not_found"}),
    "run": ("Run not found", {"code": "run_not_found"}),
    "scenario": ("Scenario not found", {"code": "scenario_not_found"}),
    "scenario_run": ("Scenario run not found", {"code": "scenario_run_not_found"}),
}


def router(jobs, scenarios, access):
    api = APIRouter(
        prefix="/api/v1",
        tags=["Automation"],
        # Explicit descriptions: FastAPI's defaults come from Python's status phrases, and 3.13
        # renamed 422, which would make the published contract depend on the Python version.
        responses={
            status: {"model": Error, "description": description}
            for status, description in (
                (401, "Unauthorized"),
                (403, "Forbidden"),
                (404, "Not Found"),
                (409, "Conflict"),
                (422, "Unprocessable Content"),
            )
        },
    )
    store = jobs.store

    def require(record, project, user, kind, role):
        if not record or not project or not access.role(user, project):
            message, detail = NOT_FOUND[kind]
            raise Problem(message, 404, dict(detail))
        access.require(user, project, role)
        return record

    def get_job(slug, user, role="reader"):
        record = store.get("job", slug)
        return require(record, record and record["project"], user, "job", role)

    def get_run(run_id, user, role="reader"):
        record = store.get("run", run_id)
        # Ad hoc runs stay on the internal API and cannot be canceled by Operators here.
        if record and record.get("trigger") != "job":
            record = None
        return require(record, record and record["project"], user, "run", role)

    def get_scenario(slug, user, role="reader"):
        record = store.get("scenario", slug)
        return require(record, record and record["project"], user, "scenario", role)

    def get_scenario_run(run_id, user, role="reader"):
        record = store.get("scenario_run", run_id)
        scenario = record and store.get("scenario", record["scenario"])
        return require(record, scenario and scenario["project"], user, "scenario_run", role)

    def authorize(request: Request):
        params = request.path_params
        role = "reader" if request.method == "GET" else "operator"
        user = request.state.user
        if "scenario" in params:
            request.state.automation_record = get_scenario(params["scenario"], user, role)
        elif "slug" in params:
            request.state.automation_record = get_job(params["slug"], user, role)
        elif "run_id" in params:
            request.state.automation_record = get_run(params["run_id"], user, role)
        elif "scenario_run_id" in params:
            request.state.automation_record = get_scenario_run(params["scenario_run_id"], user, role)

    api.dependencies.append(Depends(authorize))

    def public_jobs(records):
        latest = store.latest_runs([job["worktree"] for job in records])
        result = []
        for job in records:
            run = latest.get(job["worktree"])
            result.append(
                {
                    **{
                        key: job[key]
                        for key in ("name", "description", "project", "target", "environment", "scope")
                    },
                    "slug": job["id"],
                    "last_run": public_run(run, run["node_statuses"]) if run else None,
                }
            )
        return result

    def public_scenario(scenario):
        runs = store.scenario_runs(scenario["id"], limit=1)
        return {
            **{
                key: scenario[key]
                for key in (
                    "name",
                    "description",
                    "project",
                    "enabled",
                    "webhook",
                    "steps",
                    "parameters",
                    "schedules",
                )
            },
            "slug": scenario["id"],
            "last_run": public_scenario_run(runs[0]) if runs else None,
        }

    async def wait_for(request, record, wait, status, unfinished, reload):
        """Wait up to `wait` seconds for an active run to end, then read it again, access included.

        Meanwhile only its status is read. No server worker is reserved while waiting: each read
        briefly borrows one.
        """
        if record["status"] not in unfinished or wait <= 0:
            return record
        deadline = time.monotonic() + wait
        while (remaining := deadline - time.monotonic()) > 0 and not await request.is_disconnected():
            await asyncio.sleep(min(WAIT_POLL, remaining))
            if await run_in_threadpool(status, record["id"]) not in unfinished:
                break
        return await run_in_threadpool(reload, record["id"], request.state.user)

    @api.get("/jobs", response_model=list[Job], summary="List visible Jobs")
    def list_jobs(request: Request):
        return public_jobs(
            [job for job in store.all("job") if access.role(request.state.user, job["project"])]
        )

    @api.get("/jobs/{slug}", response_model=Job, summary="Read a Job")
    def read_job(slug: str, request: Request):
        return public_jobs([request.state.automation_record])[0]

    @api.post("/jobs/{slug}/runs", response_model=Run, status_code=202, summary="Launch a Job")
    def launch_job(
        slug: str,
        request: Request,
        data: Annotated[LaunchRequest, Body(default_factory=LaunchRequest)],
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=256)] = None,
    ):
        try:
            run = jobs.launch(
                slug,
                schemas.JobLaunch(partitions=data.partitions, partition_execution=data.partition_execution),
                requester(request),
                external_trigger=data.trigger.model_dump() if data.trigger else None,
                idempotency_key=idempotency_key,
                body=data.model_dump(),
            )
        except Problem as error:
            # Jobs code their launch errors where they are raised; statuses pass through unchanged.
            detail = error.detail if isinstance(error.detail, dict) else {"errors": error.detail}
            if "code" in detail:
                raise
            if error.status == 409 and "run" in detail:
                # Another launch reserved the Job's worktree between its admission checks.
                raise Problem(str(error), 409, {"code": "job_busy", "run": detail["run"]}) from error
            if error.status != 422:
                raise
            # Uncoded 422s come from the pinned version at execution time, such as a strict scope.
            raise Problem(str(error), 422, {"code": "invalid_project", **detail}) from error
        return public_run(run)

    @api.get("/scenarios", response_model=list[Scenario], summary="List visible scenarios")
    def list_scenarios(request: Request):
        return [
            public_scenario(scenario)
            for scenario in store.scenarios()
            if access.role(request.state.user, scenario["project"])
        ]

    @api.get("/scenarios/{scenario}", response_model=Scenario, summary="Read a scenario")
    def read_scenario(scenario: str, request: Request):
        return public_scenario(request.state.automation_record)

    @api.post(
        "/scenarios/{scenario}/runs", response_model=ScenarioRun, status_code=202, summary="Launch a scenario"
    )
    def launch_scenario(
        scenario: str,
        request: Request,
        data: Annotated[ScenarioLaunchRequest, Body(default_factory=ScenarioLaunchRequest)],
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=256)] = None,
    ):
        """Run the scenario now, as an Operator would from the interface, without confirmation."""
        trigger = {"source": "api", "client": None, "reference": None}
        if data.trigger:
            trigger.update(client=data.trigger.source, reference=data.trigger.reference)
        run = scenarios.launch(
            scenario,
            trigger=trigger,
            requester=requester(request),
            values=data.parameters,
            idempotency_key=idempotency_key,
            body=data.model_dump(),
        )
        return public_scenario_run(run)

    @api.post(
        "/scenarios/{scenario}/webhook",
        response_model=ScenarioRun,
        status_code=202,
        summary="Deliver a webhook to a scenario",
    )
    def scenario_webhook(
        scenario: str,
        request: Request,
        webhook_id: Annotated[str, Header(min_length=1, max_length=256)],
        data: Annotated[WebhookRequest, Body(default_factory=WebhookRequest)],
    ):
        """Start the scenario once per `Webhook-Id`; a repeated delivery returns its run."""
        run = scenarios.launch(
            scenario,
            trigger={"source": "webhook", "delivery": webhook_id},
            requester=requester(request),
            values=data.parameters,
            idempotency_key=webhook_id,
            body=data.model_dump(),
        )
        return public_scenario_run(run)

    @api.get(
        "/scenario-runs/{scenario_run_id}",
        response_model=ScenarioRun,
        summary="Read a scenario run, optionally waiting for completion",
    )
    async def read_scenario_run(
        scenario_run_id: str, request: Request, wait: Annotated[float, Query(ge=0, le=60)] = 0
    ):
        run = await wait_for(
            request,
            request.state.automation_record,
            wait,
            store.scenario_run_status,
            ACTIVE_SCENARIO_RUN_STATUSES,
            get_scenario_run,
        )
        return public_scenario_run(run)

    @api.post(
        "/scenario-runs/{scenario_run_id}/cancel",
        response_model=ScenarioRun,
        summary="Request cancellation of a scenario run",
    )
    def cancel_scenario_run(scenario_run_id: str, request: Request):
        return public_scenario_run(scenarios.cancel(scenario_run_id))

    @api.get("/runs/{run_id}", response_model=Run, summary="Read a run, optionally waiting for completion")
    async def read_run(run_id: str, request: Request, wait: Annotated[float, Query(ge=0, le=60)] = 0):
        run = await wait_for(
            request, request.state.automation_record, wait, store.run_status, UNFINISHED_RUN_STATUSES, get_run
        )
        return public_run(run)

    @api.post("/runs/{run_id}/cancel", response_model=Run, summary="Request cancellation of a run")
    def cancel_run(run_id: str, request: Request):
        return public_run(jobs.engine.cancel(run_id))

    @api.get(
        "/runs/{run_id}/log",
        # Errors stay JSON: only the log itself is text.
        response_class=Response,
        responses={
            200: {"description": "The text log", "content": {"text/plain": {"schema": {"type": "string"}}}}
        },
        summary="Read the current text log",
    )
    def log(run_id: str, request: Request, partition_id: str | None = None):
        run = request.state.automation_record
        if partition_id:
            storage = PartitionStorage(store, run["worktree"], run["environment"])
            try:
                storage.entry((run.get("partitions") or {}).get("manifest", ""), partition_id)
            except Problem as error:
                raise partition_problem(error) from error
            run = {**run, "nodes": storage.attempts(run_id, partition_id)}
        return PlainTextResponse(run_log(run))

    @api.get(
        "/runs/{run_id}/partitions",
        response_model=PartitionPage,
        summary="Page through immutable partition run evidence",
    )
    def run_partitions_page(
        run_id: str,
        request: Request,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        node: str | None = None,
        port: str = "result",
        search: str = "",
        status: Literal["valid", "stale", "missing", "failed"] | None = None,
    ):
        run = request.state.automation_record
        try:
            manifest = run_manifest(run)
            page = jobs.engine.partitions.page(
                run["worktree"],
                run["environment"],
                manifest=manifest,
                node=node,
                port=port,
                cursor=cursor,
                limit=limit,
                search=search,
                status=status,
                run=run_id,
            )
        except Problem as error:
            raise partition_problem(error) from error
        return public_partitions(page)

    @api.get("/openapi.json", include_in_schema=False)
    def openapi():
        return openapi_schema(api)

    return api


def openapi_schema(api: APIRouter) -> Record:
    schema = get_openapi(title="Duckpad Automation API", version="1.0.0", routes=api.routes)
    schema["components"]["securitySchemes"] = {
        "BearerAuth": {"type": "http", "scheme": "bearer"},
        "SessionCookie": {"type": "apiKey", "in": "cookie", "name": "duckpad_session"},
    }
    schema["security"] = [{"BearerAuth": []}, {"SessionCookie": []}]
    return schema
