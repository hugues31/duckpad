"""Request bodies of the HTTP API."""

import re
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

# DuckDB memory sizes: decimal or binary units, or a share of the server's memory.
MEMORY_LIMIT = re.compile(r"(\d+(?:\.\d+)?)\s*([KMGT]i?B|%)", re.IGNORECASE)
MEMORY_UNITS: dict[str, str] = {
    unit.lower(): unit for unit in ("KB", "MB", "GB", "TB", "KiB", "MiB", "GiB", "TiB", "%")
}
# Credentials are validated before any password derivation: passwords have at most 1024
# characters (see `Auth.credentials`) and usernames 64.
MAX_USERNAME = 64
MAX_PASSWORD = 1024
MAX_TOKEN = 256


class Login(BaseModel):
    username: str = Field(max_length=MAX_USERNAME)
    password: str = Field(max_length=MAX_PASSWORD)


class RenderParameter(BaseModel):
    type: str
    value: Any
    schemas: dict[str, list[dict[str, str]]] = Field(default_factory=dict)


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(max_length=MAX_TOKEN)
    password: str = Field(max_length=MAX_PASSWORD)


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(max_length=MAX_USERNAME)
    password: str | None = Field(default=None, max_length=MAX_PASSWORD)
    role: Literal["admin", "member"] = "member"
    service: StrictBool = False
    description: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def require_local_password(self):
        if not self.service and self.password is None:
            raise ValueError("A password is required for local accounts")
        return self


class NewAPIToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    expires: AwareDatetime | None = None
    # The whole API with the account's roles, only the agent API, or only its catalog tools.
    scope: Literal["full", "agent", "catalog"] = "full"


class RunDecision(BaseModel):
    """A person's answer to an agent's run request."""

    model_config = ConfigDict(extra="forbid")

    approve: StrictBool


class OAuthDecision(BaseModel):
    """A person's answer to an app's authorization request, which travels in `query`."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=8192)
    approve: bool
    # What the app may use: every agent tool, or only the catalog tools. None grants the default.
    access: Literal["agent", "catalog"] | None = None


class UserChanges(BaseModel):
    """Only the fields that are present change; null leaves a field unchanged."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "member"] | None = None
    active: StrictBool | None = None
    password: str | None = Field(default=None, max_length=MAX_PASSWORD)


class PasswordChange(BaseModel):
    current: str = Field(max_length=MAX_PASSWORD)
    password: str = Field(max_length=MAX_PASSWORD)


class ProjectRole(BaseModel):
    role: Literal["reader", "operator", "editor", "admin"]


class PythonPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool = False
    allow_builds: StrictBool = False


class JobTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tag", "branch"]
    ref: str = Field(min_length=1, max_length=240)


class JobFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    environment: str
    scope: str | None = None


class NewJob(JobFields):
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    target: JobTarget


class JobChanges(JobFields):
    revision: str


class JobPromotion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: JobTarget
    revision: str
    previous_commit: str
    commit: str


class ScenarioStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: str = Field(min_length=1, max_length=80)
    run_if: Literal["success", "failure", "always"] = "success"


class ScenarioSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    cron: str = Field(min_length=1, max_length=200)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)


class ScenarioNotification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination: str = Field(min_length=1, max_length=40)
    on: Literal["failure", "success", "always"] = "failure"


class ScenarioFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    enabled: StrictBool = True
    steps: list[ScenarioStep] = Field(min_length=1, max_length=20)
    # Names of project variables a launch can set.
    parameters: list[str] = Field(default_factory=list, max_length=20)
    schedules: list[ScenarioSchedule] = Field(default_factory=list, max_length=10)
    webhook: StrictBool = False
    notifications: list[ScenarioNotification] = Field(default_factory=list, max_length=10)


class NewScenario(ScenarioFields):
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)


class ScenarioChanges(ScenarioFields):
    revision: str


class ScenarioLaunch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=20)
    confirmed: StrictBool = False


class PartitionKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["text", "number", "date", "boolean"]
    value: str | int | float | bool


class PartitionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["all", "failed", "missing", "selected"]
    keys: list[PartitionKey] | None = None

    @model_validator(mode="after")
    def selection_keys(self):
        if (self.mode == "selected") != (self.keys is not None):
            raise ValueError("Only selected mode requires a typed key array")
        return self


class PartitionExecution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parallelism: StrictInt | None = Field(default=None, ge=1)
    on_error: Literal["stop", "continue"] | None = None


class PartitionLaunch(BaseModel):
    partitions: PartitionSelection | None = None
    partition_execution: PartitionExecution | None = None


class JobLaunch(PartitionLaunch):
    model_config = ConfigDict(extra="forbid")
    entry_point: Literal["ui", "api"] = "api"
    confirmed: StrictBool = False
    revision: str | None = None


class ConnectionGrants(BaseModel):
    connections: list[str]


class ExtensionSettings(BaseModel):
    allow_unsigned_extensions: StrictBool


class AgentSQL(BaseModel):
    """Whether agents may write SQL on published datasets (`query_catalog`)."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class SQLResources(BaseModel):
    """DuckDB threads and memory limit of each SQL session; None keeps DuckDB's automatic sizing."""

    model_config = ConfigDict(extra="forbid")

    threads: StrictInt | None = Field(default=None, ge=1, le=1024)
    memory_limit: str | None = Field(default=None, max_length=32)

    @field_validator("memory_limit")
    @classmethod
    def normalize_memory_limit(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        match = MEMORY_LIMIT.fullmatch(value.strip())
        if not match:
            raise ValueError("Enter a memory limit such as 16GB, 512MiB or 50%")
        amount, unit = match.groups()
        if float(amount) <= 0 or (unit == "%" and float(amount) > 100):
            raise ValueError("A memory limit must be positive, and at most 100%")
        return amount + MEMORY_UNITS[unit.lower()]


class ConnectionTest(BaseModel):
    """A connection as edited in its form, saved or not, and the environment whose setup to run."""

    connection: dict[str, Any]
    environment: str


class ProjectExtension(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    source: Literal["core", "community", "unsigned"]


class NewProject(BaseModel):
    name: str = "Untitled project"


class NewExample(BaseModel):
    name: str | None = None

    @field_validator("name")
    @classmethod
    def project_name(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("Project name must not be empty")
        return value


class Save(BaseModel):
    """A UI save: raw files, or a bundle serialized to files, based on an editing revision."""

    revision: str
    files: dict[str, str] | None = None
    bundle: dict[str, Any] | None = None

    @model_validator(mode="after")
    def has_content(self):
        if self.files is None and self.bundle is None:
            raise ValueError("Provide files or a bundle")
        return self


class Revert(BaseModel):
    """A commit of the branch to undo with its inverse change."""

    model_config = ConfigDict(extra="forbid")

    commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class Resolution(BaseModel):
    """`choices` keeps a side per conflicting path: the current files, the proposal, or their base."""

    choice: Literal["current", "proposal", "combined", "choices"]
    files: dict[str, str] | None = None
    choices: dict[str, Literal["current", "incoming", "base"]] | None = None


class NewTag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    message: str = Field(default="", max_length=10000)


class NewBranch(BaseModel):
    name: str
    revision: str | None = None


class GitReview(BaseModel):
    source: str


class GitDataComparison(BaseModel):
    environment: str
    node: str
    port: str = "result"
    before: str
    after: str
    key: str | None = None


class GitChoices(BaseModel):
    choices: dict[str, Literal["base", "current", "incoming"]] = Field(default_factory=dict)


class GitApply(GitChoices):
    proposal_revision: str


class RemoteState(BaseModel):
    config_revision: str


class RemoteConfiguration(RemoteState):
    url: str | None = None
    remote_branch: str = "main"


class RemoteHeads(RemoteState):
    local_head: str
    remote_head: str | None = None
    recreate: bool = False


class GitConsent(BaseModel):
    url: str = Field(max_length=2048)


class GitHosts(BaseModel):
    known_hosts: str = Field(max_length=256 * 1024)
    prefixes: list[str] = Field(default_factory=list, max_length=100)


class BranchCleanup(BaseModel):
    remove_worktree: str
    integrated_worktree: str
    expected_head: str


class Group(BaseModel):
    revision: str
    nodes: list[str]
    name: str
    parameters: dict[str, Any] | None = None
    parent: str | None = None


class VariableRename(BaseModel):
    revision: str
    name: str = Field(max_length=200)


class TypeSimulation(BaseModel):
    environment: str = "dev"
    node: str
    port: str
    column: str
    new_type: str = Field(min_length=1, max_length=256)


class GitSchemaImpact(GitApply):
    environment: str = "dev"


class ColumnRename(BaseModel):
    environment: str = "dev"
    node: str
    port: str
    column: str
    name: str = Field(min_length=1, max_length=200)
    revision: str
    token: str


class Import(BaseModel):
    revision: str
    source_worktree: str
    kind: Literal["templates", "components"]
    id: str


class Launch(PartitionLaunch):
    environment: str
    node: str | None = None
    # Run only the upstream nodes of `node`, which its preview reads.
    ancestors: StrictBool = False
    # Keep the valid results in the scope instead of computing them again; `node` always runs.
    reuse: StrictBool = False
    entry_point: str | None = None
    confirmed: StrictBool = False


class DraftPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str
    # The code to preview instead of the saved code of the node or its template.
    code: str | None = Field(default=None, max_length=1_000_000)
    # Rows read from each input; null reads every row.
    rows: StrictInt | None = 1000


class EnvironmentSettings(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    confirm_before_run: StrictBool = False
    feeds_catalog: StrictBool | None = None

    @field_validator("label")
    @classmethod
    def clean_label(cls, value):
        if not value.strip():
            raise ValueError("Provide an environment label")
        return value.strip()


class NewEnvironment(EnvironmentSettings):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]*$", max_length=64)


class Explain(BaseModel):
    environment: str
    dataset: str
    row: int
    column: str
    offset: int = Field(default=0, ge=0)
    group: str | None = None
    context: bool = False
    partition_context: dict | None = None
    page_size: int = Field(default=5, ge=1, le=100)
    operand: str | None = None


class LineageRows(Explain):
    input_dataset: str
    search: str = ""


class RowImpact(BaseModel):
    environment: str
    dataset: str
    row: int = Field(ge=0)
    choices: dict[str, int] = Field(default_factory=dict)
    offsets: dict[str, int] = Field(default_factory=dict)
    page_size: int = Field(default=5, ge=1, le=100)


class SourcePreview(BaseModel):
    file: str
    delimiter: str | None = None
    header: bool | None = None
    types: dict[str, str] | None = None
    sheet: str = ""
    all_varchar: bool = False


class SharedDescriptionEntry(BaseModel):
    """One shared table/file or column description update."""

    model_config = ConfigDict(extra="forbid")
    target: Literal["resource", "column"]
    column: str = Field(default="", max_length=512)
    description: str = Field(default="", max_length=16000)
    expected: str | None = Field(default=None, max_length=16000)

    @model_validator(mode="after")
    def require_column_name(self):
        if self.target == "column" and not self.column.strip():
            raise ValueError("Specify a column name")
        return self


class SharedDescriptionUpdate(BaseModel):
    """One or more shared description updates for a connection-backed resource."""

    model_config = ConfigDict(extra="forbid")
    connection: str = Field(min_length=1, max_length=128)
    kind: Literal["table", "file"]
    schema_name: str = Field(default="", max_length=512)
    name: str = Field(min_length=1, max_length=1024)
    entries: list[SharedDescriptionEntry] = Field(min_length=1, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def accept_schema_key(cls, data):
        # FastAPI 0.115 copies Field(alias=...) into Annotated[T, FieldInfo], which
        # raises Pydantic's UnsupportedFieldAttributeWarning under strict warnings.
        if isinstance(data, dict) and "schema" in data and "schema_name" not in data:
            updated = dict(data)
            updated["schema_name"] = updated.pop("schema")
            return updated
        return data


class CatalogFileInspect(BaseModel):
    """Inspect a single file under a storage connection to cache its column schema."""

    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)


class CatalogImportResource(BaseModel):
    """Shared description updates for one resource in a bulk catalog import."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["table", "file"]
    schema_name: str = Field(default="", max_length=512)
    name: str = Field(min_length=1, max_length=1024)
    entries: list[SharedDescriptionEntry] = Field(min_length=1, max_length=5000)

    @model_validator(mode="before")
    @classmethod
    def accept_schema_key(cls, data):
        if isinstance(data, dict) and "schema" in data and "schema_name" not in data:
            updated = dict(data)
            updated["schema_name"] = updated.pop("schema")
            return updated
        return data


class CatalogImportRequest(BaseModel):
    """Atomic batch import of shared descriptions for a table or an entire connection."""

    model_config = ConfigDict(extra="forbid")
    connection: str = Field(min_length=1, max_length=128)
    resources: list[CatalogImportResource] = Field(min_length=1, max_length=5000)


class PublishedColumns(BaseModel):
    """The columns of an output that someone chose to show and to exclude."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    shown: list[str] = Field(min_length=1, max_length=10_000)
    hidden: list[str] = Field(default_factory=list, max_length=10_000)


class NewPublishedDataset(PublishedColumns):
    # Agents and queries name a dataset by this identifier, which never changes.
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$", max_length=80)
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    node: str = Field(min_length=1, max_length=512)
    port: str = Field(default="result", min_length=1, max_length=128)
    access: Literal["members", "everyone"] = "members"
    # Saved with the project when it differs from the output's current description.
    description: str | None = Field(default=None, max_length=10_000)


class MeasureCheck(BaseModel):
    """A formula on a published output; `compute` also reads its value on the copy."""

    model_config = ConfigDict(extra="forbid")
    node: str = Field(min_length=1, max_length=512)
    port: str = Field(default="result", min_length=1, max_length=128)
    formula: str = Field(max_length=10_000)
    compute: bool = False


class RelationshipCheck(BaseModel):
    """Columns of a published output, each with the column that it matches in another dataset."""

    model_config = ConfigDict(extra="forbid")
    node: str = Field(min_length=1, max_length=512)
    port: str = Field(default="result", min_length=1, max_length=128)
    dataset: str = Field(min_length=1, max_length=80)
    columns: dict[str, str] = Field(min_length=1, max_length=20)


class QuestionQuery(BaseModel):
    """What a verified question computes: measures of its dataset, or one SELECT."""

    model_config = ConfigDict(extra="forbid")
    sql: str | None = Field(default=None, min_length=1, max_length=10_000)
    measures: list[str] = Field(default_factory=list, max_length=50)
    group_by: list[str] = Field(default_factory=list, max_length=50)
    filters: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=50)
    period: dict[str, str] | None = None
    order: list[tuple[str, Literal["asc", "desc"]]] = Field(default_factory=list, max_length=50)
    limit: int = Field(default=50, ge=1, le=500)

    @model_validator(mode="after")
    def choose_one_form(self):
        if bool(self.sql) == bool(self.measures):
            raise ValueError("Send either measures or SQL")
        return self


class SeenAnswer(BaseModel):
    """The rows that someone had before their eyes when they verified them."""

    model_config = ConfigDict(extra="forbid")
    columns: list[str] = Field(max_length=1_000)
    rows: list[list[JsonValue]] = Field(max_length=500)
    truncated: bool = False


class NewVerifiedQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500, pattern=r"\S")
    query: QuestionQuery
    answer: SeenAnswer
    # The period it covers is over: its answer must not change any more.
    closed: bool = False
    # The words of the question that this one replaces.
    replaces: str | None = Field(default=None, max_length=500)


class PublishedDatasetChanges(BaseModel):
    """Only the fields that are present change; `shown` and `hidden` change together."""

    model_config = ConfigDict(extra="forbid")
    revision: str
    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    access: Literal["members", "everyone"] | None = None
    shown: list[str] | None = Field(default=None, min_length=1, max_length=10_000)
    hidden: list[str] | None = Field(default=None, max_length=10_000)

    @model_validator(mode="after")
    def choose_columns_together(self):
        if (self.shown is None) != (self.hidden is None):
            raise ValueError("Send the shown and the hidden columns together")
        return self
