"""Relational instance metadata. Public API responses are assembled by services.

Timestamps are text of one fixed width (see `util.timestamp`): SQL compares and sorts them.
"""

from typing import Any

from sqlalchemy import JSON, CheckConstraint, Column, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "user"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'member')", name="user_role"),
        UniqueConstraint("oidc_issuer", "oidc_subject", name="user_oidc_identity"),
        CheckConstraint(
            "(service = 0 AND ((oidc_issuer IS NULL AND oidc_subject IS NULL AND password_hash IS NOT NULL) "
            "OR (oidc_issuer IS NOT NULL AND oidc_subject IS NOT NULL AND password_hash IS NULL))) "
            "OR (service = 1 AND role = 'member' AND oidc_issuer IS NULL AND oidc_subject IS NULL "
            "AND password_hash IS NULL)",
            name="user_credentials",
        ),
    )
    id: str = Field(primary_key=True)
    username: str
    username_key: str = Field(unique=True)
    role: str
    active: bool
    service: bool = False
    description: str = ""
    # A scrypt hash that names its parameters (see `auth.hash_password`).
    password_hash: str | None = None
    oidc_issuer: str | None = None
    oidc_subject: str | None = None
    # Incremented to sign out every session of the account: deactivation, a new password.
    session_version: int = 0
    commit_identity: dict | None = Field(default=None, sa_type=JSON)


class LoginSession(SQLModel, table=True):
    __tablename__ = "session"
    id: str = Field(primary_key=True)
    user: str = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    expires: str = Field(index=True)
    # The account's `session_version` when the session started.
    version: int
    oidc_revision: str | None = None


class APIToken(SQLModel, table=True):
    __tablename__ = "api_token"
    __table_args__ = (CheckConstraint("scope IN ('full', 'agent', 'catalog')", name="api_token_scope"),)
    id: str = Field(primary_key=True)
    user: str = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    hash: str = Field(unique=True)
    name: str
    # The whole API with the account's roles, only the agent API, or only its catalog tools.
    scope: str
    created: str
    expires: str | None = None
    last_used: str | None = None


class Project(SQLModel, table=True):
    __tablename__ = "project"
    __table_args__ = (
        ForeignKeyConstraint(
            ["main", "id"],
            ["worktree.id", "worktree.project"],
            name="project_main_worktree",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    id: str = Field(primary_key=True)
    name: str
    main: str
    created: str


class Worktree(SQLModel, table=True):
    __tablename__ = "worktree"
    __table_args__ = (
        UniqueConstraint("id", "project", name="worktree_project_identity"),
        UniqueConstraint("project", "branch", name="worktree_project_branch"),
    )
    id: str = Field(primary_key=True)
    project: str = Field(foreign_key="project.id", ondelete="CASCADE", index=True)
    branch: str
    path: str = Field(unique=True)
    read_only: bool = False


class Job(SQLModel, table=True):
    __tablename__ = "job"
    __table_args__ = (
        ForeignKeyConstraint(
            ["worktree", "project"],
            ["worktree.id", "worktree.project"],
            ondelete="CASCADE",
            name="job_worktree_project",
        ),
    )
    # The immutable instance-wide slug is the primary key.
    id: str = Field(primary_key=True)
    project: str = Field(index=True)
    worktree: str = Field(unique=True)
    name: str
    description: str
    environment: str
    scope: str | None = None
    target: dict = Field(sa_type=JSON)
    versions: list = Field(default_factory=list, sa_type=JSON)
    revision: str


class Scenario(SQLModel, table=True):
    __tablename__ = "scenario"
    # The immutable instance-wide slug is the primary key.
    id: str = Field(primary_key=True)
    project: str = Field(foreign_key="project.id", ondelete="CASCADE", index=True)
    name: str
    description: str
    enabled: bool
    # Ordered Job steps, launch parameters, cron schedules and notification rules.
    steps: list = Field(default_factory=list, sa_type=JSON)
    parameters: list = Field(default_factory=list, sa_type=JSON)
    schedules: list = Field(default_factory=list, sa_type=JSON)
    webhook: bool = False
    notifications: list = Field(default_factory=list, sa_type=JSON)
    revision: str


class ScenarioRun(SQLModel, table=True):
    __tablename__ = "scenario_run"
    __table_args__ = (Index("scenario_run_started", "scenario", "started"),)
    id: str = Field(primary_key=True)
    scenario: str = Field(foreign_key="scenario.id", ondelete="CASCADE")
    status: str = Field(index=True)
    started: str
    finished: str | None = None
    snapshot: dict = Field(sa_type=JSON)


class ProjectMember(SQLModel, table=True):
    __tablename__ = "project_member"
    __table_args__ = (
        CheckConstraint("role IN ('reader', 'operator', 'editor', 'admin')", name="project_member_role"),
    )
    project: str = Field(primary_key=True, foreign_key="project.id", ondelete="CASCADE")
    user: str = Field(primary_key=True, foreign_key="user.id", ondelete="CASCADE", index=True)
    role: str


class JobIdempotency(SQLModel, table=True):
    __tablename__ = "job_idempotency"
    job: str = Field(primary_key=True, foreign_key="job.id", ondelete="CASCADE")
    key: str = Field(primary_key=True)
    request_hash: str
    run: str = Field(foreign_key="run.id", ondelete="CASCADE")
    expires: str = Field(index=True)


class ScenarioIdempotency(SQLModel, table=True):
    """The scenario run that a webhook `Webhook-Id` or an API `Idempotency-Key` admitted.

    `source` is the trigger that used the key, `webhook` or `api`: each has its own keys.
    """

    __tablename__ = "scenario_idempotency"
    __table_args__ = (CheckConstraint("source IN ('api', 'webhook')", name="scenario_idempotency_source"),)
    scenario: str = Field(primary_key=True, foreign_key="scenario.id", ondelete="CASCADE")
    source: str = Field(primary_key=True)
    key: str = Field(primary_key=True)
    request_hash: str
    run: str = Field(foreign_key="scenario_run.id", ondelete="CASCADE")
    expires: str = Field(index=True)


# A custom connector type, or an administrator's override of a built-in one.
class Connector(SQLModel, table=True):
    __tablename__ = "connector"
    id: str = Field(primary_key=True)
    name: str | None = None
    definition: dict = Field(sa_type=JSON)


class Connection(SQLModel, table=True):
    __tablename__ = "connection"
    __table_args__ = (
        CheckConstraint(
            "description_editors IN ('editors', 'admins')",
            name="connection_description_editors",
        ),
    )
    id: str = Field(primary_key=True)
    name: str
    # A built-in connector or a stored one; built-in definitions come with the release, not the database.
    connector: str = Field(index=True)
    secret_fields: list[str] = Field(sa_type=JSON)
    # Who may edit shared descriptions kept with this connection: authorized project editors or instance admins only.
    description_editors: str = Field(default="editors")


class SharedDescription(SQLModel, table=True):
    """A shared table, file or column description kept with its connection in the instance database."""

    __tablename__ = "shared_description"
    __table_args__ = (
        CheckConstraint("resource_kind IN ('table', 'file')", name="shared_description_resource_kind"),
        CheckConstraint("target_kind IN ('resource', 'column')", name="shared_description_target_kind"),
    )
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    resource_kind: str = Field(primary_key=True)
    schema_name: str = Field(primary_key=True)
    resource_name: str = Field(primary_key=True)
    target_kind: str = Field(primary_key=True)
    column_name: str = Field(primary_key=True)
    description: str
    updated_by: str | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    updated_by_name: str
    updated_at: str


class SharedDescriptionHistory(SQLModel, table=True):
    """Audit trail of every shared description change: previous text, new text, author and timestamp."""

    __tablename__ = "shared_description_history"
    __table_args__ = (
        CheckConstraint(
            "resource_kind IN ('table', 'file')", name="shared_description_history_resource_kind"
        ),
        CheckConstraint(
            "target_kind IN ('resource', 'column')", name="shared_description_history_target_kind"
        ),
        Index(
            "shared_description_history_lookup",
            "connection",
            "resource_kind",
            "schema_name",
            "resource_name",
            "changed_at",
        ),
    )
    id: str = Field(primary_key=True)
    connection: str = Field(foreign_key="connection.id", ondelete="CASCADE", index=True)
    resource_kind: str
    schema_name: str
    resource_name: str
    target_kind: str
    column_name: str
    previous_description: str
    description: str
    author_id: str | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    author_name: str
    changed_at: str


class DatabaseComment(SQLModel, table=True):
    """Cached table, view and column comments read from an attached database during schema discovery."""

    __tablename__ = "database_comment"
    __table_args__ = (
        CheckConstraint("target_kind IN ('resource', 'column')", name="database_comment_target_kind"),
    )
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True, foreign_key="environment.id", ondelete="CASCADE", index=True)
    schema_name: str = Field(primary_key=True)
    table_name: str = Field(primary_key=True)
    target_kind: str = Field(primary_key=True)
    column_name: str = Field(primary_key=True)
    comment: str
    observed_at: str


class Environment(SQLModel, table=True):
    __tablename__ = "environment"
    __table_args__ = (
        Index(
            "environment_feeds_catalog_unique",
            "feeds_catalog",
            unique=True,
            sqlite_where=text("feeds_catalog = 1"),
        ),
    )
    id: str = Field(primary_key=True)
    label: str
    color: str
    confirm_before_run: bool
    feeds_catalog: bool = False


class CatalogConnectionState(SQLModel, table=True):
    """Last schema discovery status of a connection in one environment."""

    __tablename__ = "catalog_connection_state"
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True, foreign_key="environment.id", ondelete="CASCADE", index=True)
    refreshed_at: str | None = None
    truncated: bool = False
    last_error: str | None = None
    last_error_at: str | None = None


class CatalogTable(SQLModel, table=True):
    """Cached tables and views discovered for a database connection in one environment."""

    __tablename__ = "catalog_table"
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True, foreign_key="environment.id", ondelete="CASCADE", index=True)
    schema_name: str = Field(primary_key=True)
    table_name: str = Field(primary_key=True)
    is_view: bool = False
    observed_at: str


class CatalogColumn(SQLModel, table=True):
    """Cached column names, order and types for a connection table or storage file."""

    __tablename__ = "catalog_column"
    __table_args__ = (
        CheckConstraint("resource_kind IN ('table', 'file')", name="catalog_column_resource_kind"),
        Index(
            "catalog_column_resource_order",
            "connection",
            "environment",
            "resource_kind",
            "schema_name",
            "resource_name",
            "ordinal",
        ),
    )
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True, foreign_key="environment.id", ondelete="CASCADE", index=True)
    resource_kind: str = Field(primary_key=True)
    schema_name: str = Field(primary_key=True)
    resource_name: str = Field(primary_key=True)
    column_name: str = Field(primary_key=True)
    ordinal: int
    data_type: str
    observed_at: str


class ConnectionEnvironment(SQLModel, table=True):
    __tablename__ = "connection_environment"
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True, foreign_key="environment.id", ondelete="CASCADE", index=True)
    parameters: dict = Field(sa_type=JSON)


class ProjectConnection(SQLModel, table=True):
    __tablename__ = "project_connection"
    project: str = Field(primary_key=True, foreign_key="project.id", ondelete="CASCADE")
    connection: str = Field(primary_key=True, foreign_key="connection.id", ondelete="CASCADE", index=True)


class Conflict(SQLModel, table=True):
    __tablename__ = "conflict"
    id: str = Field(primary_key=True)
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE", index=True)
    snapshot: dict = Field(sa_type=JSON)


class Run(SQLModel, table=True):
    __tablename__ = "run"
    __table_args__ = (
        ForeignKeyConstraint(
            ["worktree", "project"],
            ["worktree.id", "worktree.project"],
            ondelete="CASCADE",
            name="run_worktree_project",
        ),
        Index("run_project_started", "project", "started"),
        Index("run_worktree_started", "worktree", "started"),
    )
    id: str = Field(primary_key=True)
    project: str
    worktree: str
    # Historical environment names survive environment deletion.
    environment: str = Field(index=True)
    status: str = Field(index=True)
    started: str
    finished: str | None = None
    duration: float | None = None
    snapshot: dict = Field(sa_type=JSON)


class Artifact(SQLModel, table=True):
    __tablename__ = "artifact"
    __table_args__ = (CheckConstraint("size >= 0", name="artifact_size"),)
    id: str = Field(primary_key=True)
    run: str = Field(foreign_key="run.id", ondelete="CASCADE", index=True)
    project: str = Field(foreign_key="project.id", ondelete="CASCADE", index=True)
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE", index=True)
    environment: str
    node: str
    filename: str
    media_type: str
    size: int
    signature: list = Field(sa_type=JSON)
    storage_kind: str


class PartitionManifest(SQLModel, table=True):
    __tablename__ = "partition_manifest"
    __table_args__ = (Index("partition_manifest_lookup", "worktree", "environment", "signature", "created"),)
    id: str = Field(primary_key=True)
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE")
    environment: str
    run: str = Field(foreign_key="run.id", ondelete="CASCADE", index=True)
    signature: str
    created: str
    evidence: dict = Field(sa_type=JSON)


class PartitionEntry(SQLModel, table=True):
    __tablename__ = "partition_entry"
    __table_args__ = (UniqueConstraint("manifest", "partition_id", name="partition_entry_identity"),)
    manifest: str = Field(primary_key=True, foreign_key="partition_manifest.id", ondelete="CASCADE")
    ordinal: int = Field(primary_key=True)
    partition_id: str
    key_hash: str
    evidence: dict = Field(sa_type=JSON)


class PartitionAttempt(SQLModel, table=True):
    __tablename__ = "partition_attempt"
    run: str = Field(primary_key=True, foreign_key="run.id", ondelete="CASCADE")
    partition_id: str = Field(primary_key=True)
    node: str = Field(primary_key=True)
    state: dict = Field(sa_type=JSON)


class PartitionResult(SQLModel, table=True):
    __tablename__ = "partition_result"
    worktree: str = Field(primary_key=True, foreign_key="worktree.id", ondelete="CASCADE")
    environment: str = Field(primary_key=True)
    node: str = Field(primary_key=True)
    key_hash: str = Field(primary_key=True)
    state: dict = Field(sa_type=JSON)


class PartitionOutput(SQLModel, table=True):
    __tablename__ = "partition_output"
    __table_args__ = (Index("partition_output_lookup", "worktree", "environment", "node", "key_hash"),)
    id: str = Field(primary_key=True, foreign_key="artifact.id", ondelete="CASCADE")
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE")
    environment: str
    node: str
    key_hash: str
    dataset: str = Field(index=True)
    mandatory: bool
    evidence: dict = Field(sa_type=JSON)


class ExportResult(SQLModel, table=True):
    __tablename__ = "export_result"
    __table_args__ = (UniqueConstraint("worktree", "environment", "node", name="export_result_node"),)
    id: str = Field(primary_key=True)
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE", index=True)
    environment: str
    node: str
    run: str = Field(foreign_key="run.id", ondelete="CASCADE", index=True)
    artifact: str | None = Field(default=None, foreign_key="artifact.id", ondelete="SET NULL", index=True)
    status: str | None = None
    run_status: str
    fingerprint: str | None = None
    commit: str
    started: str


class PublishedDataset(SQLModel, table=True):
    """An output offered to readers: who reads it, which columns, and the copy of its rows."""

    __tablename__ = "published_dataset"
    __table_args__ = (
        CheckConstraint("access IN ('members', 'everyone')", name="published_dataset_access"),
        UniqueConstraint("project", "node", "port", name="published_dataset_output"),
    )
    # The immutable instance-wide identifier is the primary key.
    id: str = Field(primary_key=True)
    project: str = Field(foreign_key="project.id", ondelete="CASCADE")
    node: str
    port: str
    name: str
    access: str
    # The columns someone chose to show or to exclude. Any other column of the output appeared
    # since: it stays excluded until someone shows it.
    shown: list[str] = Field(sa_type=JSON)
    hidden: list[str] = Field(sa_type=JSON)
    created: str
    revision: str
    # The current copy: its file, its columns and the run that produced it; None until the first one.
    data: dict | None = Field(default=None, sa_type=JSON)
    # Why the latest update could not be written; the previous copy stays readable.
    failure: dict | None = Field(default=None, sa_type=JSON)


class VerifiedAnswer(SQLModel, table=True):
    """What the query of a verified question answers on this instance; the question is in Git."""

    __tablename__ = "verified_answer"
    dataset: str = Field(primary_key=True, foreign_key="published_dataset.id", ondelete="CASCADE")
    # The digest of the query: an answer stays that of its query, whatever the question's words.
    query: str = Field(primary_key=True)
    # What the last check of the query found, without any value of the data.
    state: dict = Field(sa_type=JSON)
    # The columns that the reference and the last check read, by dataset.
    read: dict = Field(sa_type=JSON)
    # The rows that someone verified; None when they were never verified on this instance.
    reference: dict | None = Field(default=None, sa_type=JSON)


class Setting(SQLModel, table=True):
    __tablename__ = "setting"
    id: str = Field(primary_key=True)
    value: Any = Field(sa_column=Column(JSON, nullable=False))


class AssistantConversation(SQLModel, table=True):
    __tablename__ = "assistant_conversation"
    __table_args__ = (Index("assistant_owner_updated", "user", "updated"),)
    id: str = Field(primary_key=True)
    user: str = Field(foreign_key="user.id", ondelete="CASCADE")
    title: str
    updated: str
    allow_data: bool
    messages: list = Field(sa_type=JSON)
    turns: list = Field(sa_type=JSON)


class SSHKey(SQLModel, table=True):
    __tablename__ = "ssh_key"
    user: str = Field(primary_key=True, foreign_key="user.id", ondelete="CASCADE")
    id: str = Field(unique=True)
    private_key: str
    public_key: str
    fingerprint: str
    created: str


class GitConsent(SQLModel, table=True):
    __tablename__ = "git_consent"
    project: str = Field(primary_key=True, foreign_key="project.id", ondelete="CASCADE")
    user: str = Field(primary_key=True, foreign_key="user.id", ondelete="CASCADE", index=True)
    url: str
    confirmed: str


class GitRemote(SQLModel, table=True):
    __tablename__ = "git_remote"
    project: str = Field(primary_key=True, foreign_key="project.id", ondelete="CASCADE")
    url: str | None = None
    version: str
    mappings: dict = Field(sa_type=JSON)
    checked: str | None = None
    seen: list = Field(default_factory=list, sa_type=JSON)


class OAuthClient(SQLModel, table=True):
    """An app that asks users for agent access: registered (RFC 7591) or a client metadata document."""

    __tablename__ = "oauth_client"
    __table_args__ = (
        CheckConstraint(
            "auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name="oauth_client_auth_method",
        ),
    )
    # A generated identifier, or the HTTPS address of the client's metadata document.
    id: str = Field(primary_key=True)
    name: str | None = None
    redirect_uris: list[str] = Field(sa_type=JSON)
    auth_method: str
    secret_hash: str | None = None
    document: bool = False
    created: str
    # When a metadata document was last read from its publisher.
    fetched: str | None = None
    # Registration, document fetch or latest authorization; idle apps without grants are deleted.
    last_used: str = Field(index=True)


class OAuthGrant(SQLModel, table=True):
    """One account's authorization of one app, renewed by rotating refresh tokens."""

    __tablename__ = "oauth_grant"
    id: str = Field(primary_key=True)
    user: str = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    client: str = Field(foreign_key="oauth_client.id", ondelete="CASCADE", index=True)
    scope: str
    resource: str
    created: str
    last_used: str | None = None
    expires: str = Field(index=True)


class OAuthToken(SQLModel, table=True):
    """Access and refresh tokens, stored by hash; a used refresh token stays to detect its replay."""

    __tablename__ = "oauth_token"
    __table_args__ = (CheckConstraint("kind IN ('access', 'refresh')", name="oauth_token_kind"),)
    id: str = Field(primary_key=True)
    grant: str = Field(foreign_key="oauth_grant.id", ondelete="CASCADE", index=True)
    kind: str
    expires: str = Field(index=True)
    used: str | None = None


class OAuthCode(SQLModel, table=True):
    """Single-use authorization codes, stored by hash with their PKCE challenge."""

    __tablename__ = "oauth_code"
    id: str = Field(primary_key=True)
    client: str = Field(foreign_key="oauth_client.id", ondelete="CASCADE", index=True)
    user: str = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    redirect_uri: str
    challenge: str
    scope: str
    resource: str
    expires: str = Field(index=True)
    # Set when the code is exchanged: replaying it revokes that grant.
    grant: str | None = None


class RunApproval(SQLModel, table=True):
    """An agent's request to run a branch, and the decision of the person who reviewed it."""

    __tablename__ = "run_approval"
    id: str = Field(primary_key=True)
    worktree: str = Field(foreign_key="worktree.id", ondelete="CASCADE", index=True)
    branch: str
    # The commit the reviewer inspects; the approval covers no other.
    commit: str
    requester: str = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    # The API token or app authorization that asked: no other credential reads or launches the request.
    owner: str
    token_name: str
    plan: dict = Field(sa_type=JSON)
    created: str
    expires: str = Field(index=True)
    decision: bool | None = None
    reviewer: str | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    decided: str | None = None
    # Set before the launch is admitted, so that a lost answer never makes an approval replayable.
    consumed: bool = False
    run: str | None = Field(default=None, foreign_key="run.id", ondelete="SET NULL")
