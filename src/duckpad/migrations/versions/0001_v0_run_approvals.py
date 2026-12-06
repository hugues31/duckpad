"""Create the v0 baseline schema and default environments on a fresh database."""

import sqlalchemy as sa
from alembic import op

revision = "0001_v0_run_approvals"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "connection",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("connector", sa.String(), nullable=False),
        sa.Column("secret_fields", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_connection_connector"), "connection", ["connector"], unique=False)
    op.create_table(
        "connector",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "environment",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("color", sa.String(), nullable=False),
        sa.Column("confirm_before_run", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "oidc_transaction",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("browser", sa.String(), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("verifier", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("provider", sa.JSON(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oidc_transaction_expires"), "oidc_transaction", ["expires"], unique=False)
    op.create_table(
        "project",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("main", sa.String(), nullable=False),
        sa.Column("created", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["main", "id"],
            ["worktree.id", "worktree.project"],
            name="project_main_worktree",
            initially="DEFERRED",
            deferrable=True,
            use_alter=True,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "setting",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "user",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("username_key", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("service", sa.Boolean(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("salt", sa.String(), nullable=True),
        sa.Column("hash", sa.String(), nullable=True),
        sa.Column("oidc_issuer", sa.String(), nullable=True),
        sa.Column("oidc_subject", sa.String(), nullable=True),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("commit_identity", sa.JSON(), nullable=True),
        sa.CheckConstraint(
            "(service = 0 AND ((oidc_issuer IS NULL AND oidc_subject IS NULL AND salt IS NOT NULL AND hash IS NOT NULL) OR (oidc_issuer IS NOT NULL AND oidc_subject IS NOT NULL AND salt IS NULL AND hash IS NULL))) OR (service = 1 AND role = 'member' AND oidc_issuer IS NULL AND oidc_subject IS NULL AND salt IS NULL AND hash IS NULL)",
            name="user_credentials",
        ),
        sa.CheckConstraint("role IN ('admin', 'member')", name="user_role"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject", name="user_oidc_identity"),
        sa.UniqueConstraint("username_key"),
    )
    op.create_table(
        "api_token",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("hash", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=True),
        sa.Column("last_used", sa.Float(), nullable=True),
        sa.CheckConstraint("scope IN ('full', 'agent')", name="api_token_scope"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hash"),
    )
    op.create_index(op.f("ix_api_token_user"), "api_token", ["user"], unique=False)
    op.create_table(
        "assistant_conversation",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=True),
        sa.Column("branch", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("updated", sa.String(), nullable=False),
        sa.Column("allow_data", sa.Boolean(), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=False),
        sa.Column("turns", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("assistant_owner_updated", "assistant_conversation", ["user", "updated"], unique=False)
    op.create_table(
        "connection_environment",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment"], ["environment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("connection", "environment"),
    )
    op.create_index(
        op.f("ix_connection_environment_environment"), "connection_environment", ["environment"], unique=False
    )
    op.create_table(
        "git_consent",
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("confirmed", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project", "user"),
    )
    op.create_index(op.f("ix_git_consent_user"), "git_consent", ["user"], unique=False)
    op.create_table(
        "git_remote",
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("mappings", sa.JSON(), nullable=False),
        sa.Column("checked", sa.String(), nullable=True),
        sa.Column("seen", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project"),
    )
    op.create_table(
        "project_connection",
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("connection", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project", "connection"),
    )
    op.create_index(
        op.f("ix_project_connection_connection"), "project_connection", ["connection"], unique=False
    )
    op.create_table(
        "project_member",
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.CheckConstraint("role IN ('reader', 'operator', 'editor', 'admin')", name="project_member_role"),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project", "user"),
    )
    op.create_index(op.f("ix_project_member_user"), "project_member", ["user"], unique=False)
    op.create_table(
        "session",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("credential", sa.String(), nullable=True),
        sa.Column("oidc_revision", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_session_expires"), "session", ["expires"], unique=False)
    op.create_index(op.f("ix_session_user"), "session", ["user"], unique=False)
    op.create_table(
        "ssh_key",
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("private_key", sa.String(), nullable=False),
        sa.Column("public_key", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("created", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user"),
        sa.UniqueConstraint("id"),
    )
    op.create_table(
        "worktree",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("branch", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("read_only", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "project", name="worktree_project_identity"),
        sa.UniqueConstraint("path"),
        sa.UniqueConstraint("project", "branch", name="worktree_project_branch"),
    )
    op.create_index(op.f("ix_worktree_project"), "worktree", ["project"], unique=False)
    op.create_table(
        "conflict",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_conflict_worktree"), "conflict", ["worktree"], unique=False)
    op.create_table(
        "job",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=True),
        sa.Column("target", sa.JSON(), nullable=False),
        sa.Column("versions", sa.JSON(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["worktree", "project"],
            ["worktree.id", "worktree.project"],
            name="job_worktree_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("worktree"),
    )
    op.create_index(op.f("ix_job_project"), "job", ["project"], unique=False)
    op.create_table(
        "scenario",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("schedules", sa.JSON(), nullable=False),
        sa.Column("webhook", sa.Boolean(), nullable=False),
        sa.Column("notifications", sa.JSON(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_scenario_project"), "scenario", ["project"], unique=False)
    op.create_table(
        "scenario_run",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("scenario", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started", sa.String(), nullable=False),
        sa.Column("finished", sa.String(), nullable=True),
        sa.Column("delivery", sa.String(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["scenario"], ["scenario.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_scenario_run_status"), "scenario_run", ["status"], unique=False)
    op.create_index("scenario_run_delivery", "scenario_run", ["scenario", "delivery"], unique=False)
    op.create_index("scenario_run_started", "scenario_run", ["scenario", "started"], unique=False)
    op.create_table(
        "partition_result",
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("worktree", "environment", "node", "key_hash"),
    )
    op.create_table(
        "revision",
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("worktree", "revision"),
    )
    op.create_table(
        "run",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started", sa.String(), nullable=False),
        sa.Column("finished", sa.String(), nullable=True),
        sa.Column("duration", sa.Float(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["worktree", "project"],
            ["worktree.id", "worktree.project"],
            name="run_worktree_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_run_environment"), "run", ["environment"], unique=False)
    op.create_index(op.f("ix_run_status"), "run", ["status"], unique=False)
    op.create_index("run_project_started", "run", ["project", "started"], unique=False)
    op.create_index("run_worktree_started", "run", ["worktree", "started"], unique=False)
    op.create_table(
        "artifact",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("media_type", sa.String(), nullable=False),
        sa.Column("storage_kind", sa.String(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("signature", sa.JSON(), nullable=False),
        sa.CheckConstraint("size >= 0", name="artifact_size"),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_artifact_project"), "artifact", ["project"], unique=False)
    op.create_index(op.f("ix_artifact_run"), "artifact", ["run"], unique=False)
    op.create_index(op.f("ix_artifact_worktree"), "artifact", ["worktree"], unique=False)
    op.create_table(
        "job_idempotency",
        sa.Column("job", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["job"], ["job.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("job", "key"),
    )
    op.create_index(op.f("ix_job_idempotency_expires"), "job_idempotency", ["expires"], unique=False)
    op.create_table(
        "partition_attempt",
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("partition_id", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run", "partition_id", "node"),
    )
    op.create_table(
        "partition_manifest",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("signature", sa.String(), nullable=False),
        sa.Column("created", sa.String(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_partition_manifest_run"), "partition_manifest", ["run"], unique=False)
    op.create_index(
        "partition_manifest_lookup",
        "partition_manifest",
        ["worktree", "environment", "signature", "created"],
        unique=False,
    )
    op.create_table(
        "export_result",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("artifact", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("run_status", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=True),
        sa.Column("commit", sa.String(), nullable=False),
        sa.Column("started", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["artifact"], ["artifact.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("worktree", "environment", "node", name="export_result_node"),
    )
    op.create_index(op.f("ix_export_result_artifact"), "export_result", ["artifact"], unique=False)
    op.create_index(op.f("ix_export_result_run"), "export_result", ["run"], unique=False)
    op.create_index(op.f("ix_export_result_worktree"), "export_result", ["worktree"], unique=False)
    op.create_table(
        "partition_entry",
        sa.Column("manifest", sa.String(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("partition_id", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["manifest"], ["partition_manifest.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("manifest", "ordinal"),
        sa.UniqueConstraint("manifest", "partition_id", name="partition_entry_identity"),
    )
    op.create_table(
        "partition_output",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("dataset", sa.String(), nullable=False),
        sa.Column("mandatory", sa.Boolean(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["id"], ["artifact.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_partition_output_dataset"), "partition_output", ["dataset"], unique=False)
    op.create_index(
        "partition_output_lookup",
        "partition_output",
        ["worktree", "environment", "node", "key_hash"],
        unique=False,
    )

    op.create_table(
        "oauth_client",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("auth_method", sa.String(), nullable=False),
        sa.Column("secret_hash", sa.String(), nullable=True),
        sa.Column("document", sa.Boolean(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("fetched", sa.Float(), nullable=True),
        sa.Column("last_used", sa.Float(), nullable=False),
        sa.CheckConstraint(
            "auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name="oauth_client_auth_method",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_client_last_used"), "oauth_client", ["last_used"], unique=False)
    op.create_table(
        "oauth_grant",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("client", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("resource", sa.String(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("last_used", sa.Float(), nullable=True),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["client"], ["oauth_client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_grant_client"), "oauth_grant", ["client"], unique=False)
    op.create_index(op.f("ix_oauth_grant_expires"), "oauth_grant", ["expires"], unique=False)
    op.create_index(op.f("ix_oauth_grant_user"), "oauth_grant", ["user"], unique=False)
    op.create_table(
        "oauth_token",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("grant", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.Column("used", sa.Float(), nullable=True),
        sa.CheckConstraint("kind IN ('access', 'refresh')", name="oauth_token_kind"),
        sa.ForeignKeyConstraint(["grant"], ["oauth_grant.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_token_expires"), "oauth_token", ["expires"], unique=False)
    op.create_index(op.f("ix_oauth_token_grant"), "oauth_token", ["grant"], unique=False)
    op.create_table(
        "oauth_code",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("client", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False),
        sa.Column("redirect_uri", sa.String(), nullable=False),
        sa.Column("challenge", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("resource", sa.String(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.Column("grant", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["client"], ["oauth_client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_code_client"), "oauth_code", ["client"], unique=False)
    op.create_index(op.f("ix_oauth_code_expires"), "oauth_code", ["expires"], unique=False)
    op.create_index(op.f("ix_oauth_code_user"), "oauth_code", ["user"], unique=False)
    op.create_table(
        "run_approval",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("branch", sa.String(), nullable=False),
        sa.Column("commit", sa.String(), nullable=False),
        sa.Column("requester", sa.String(), nullable=False),
        sa.Column("owner", sa.String(), nullable=False),
        sa.Column("token_name", sa.String(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
        sa.Column("decision", sa.Boolean(), nullable=True),
        sa.Column("reviewer", sa.String(), nullable=True),
        sa.Column("decided", sa.Float(), nullable=True),
        sa.Column("consumed", sa.Boolean(), nullable=False),
        sa.Column("run", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["requester"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewer"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["run"], ["run.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_run_approval_expires"), "run_approval", ["expires"], unique=False)
    op.create_index(op.f("ix_run_approval_requester"), "run_approval", ["requester"], unique=False)
    op.create_index(op.f("ix_run_approval_worktree"), "run_approval", ["worktree"], unique=False)

    op.bulk_insert(
        sa.table(
            "environment",
            sa.column("id"),
            sa.column("label"),
            sa.column("color"),
            sa.column("confirm_before_run", sa.Boolean()),
        ),
        [
            {"id": "dev", "label": "dev", "color": "#31a878", "confirm_before_run": False},
            {"id": "prod", "label": "prod", "color": "#e05252", "confirm_before_run": True},
        ],
    )


def downgrade():
    op.drop_index(op.f("ix_run_approval_worktree"), table_name="run_approval")
    op.drop_index(op.f("ix_run_approval_requester"), table_name="run_approval")
    op.drop_index(op.f("ix_run_approval_expires"), table_name="run_approval")
    op.drop_table("run_approval")
    op.drop_index(op.f("ix_oauth_code_user"), table_name="oauth_code")
    op.drop_index(op.f("ix_oauth_code_expires"), table_name="oauth_code")
    op.drop_index(op.f("ix_oauth_code_client"), table_name="oauth_code")
    op.drop_table("oauth_code")
    op.drop_index(op.f("ix_oauth_token_grant"), table_name="oauth_token")
    op.drop_index(op.f("ix_oauth_token_expires"), table_name="oauth_token")
    op.drop_table("oauth_token")
    op.drop_index(op.f("ix_oauth_grant_user"), table_name="oauth_grant")
    op.drop_index(op.f("ix_oauth_grant_expires"), table_name="oauth_grant")
    op.drop_index(op.f("ix_oauth_grant_client"), table_name="oauth_grant")
    op.drop_table("oauth_grant")
    op.drop_index(op.f("ix_oauth_client_last_used"), table_name="oauth_client")
    op.drop_table("oauth_client")
    op.drop_index("partition_output_lookup", table_name="partition_output")
    op.drop_index(op.f("ix_partition_output_dataset"), table_name="partition_output")
    op.drop_table("partition_output")
    op.drop_table("partition_entry")
    op.drop_index(op.f("ix_export_result_worktree"), table_name="export_result")
    op.drop_index(op.f("ix_export_result_run"), table_name="export_result")
    op.drop_index(op.f("ix_export_result_artifact"), table_name="export_result")
    op.drop_table("export_result")
    op.drop_index("partition_manifest_lookup", table_name="partition_manifest")
    op.drop_index(op.f("ix_partition_manifest_run"), table_name="partition_manifest")
    op.drop_table("partition_manifest")
    op.drop_table("partition_attempt")
    op.drop_index(op.f("ix_job_idempotency_expires"), table_name="job_idempotency")
    op.drop_table("job_idempotency")
    op.drop_index(op.f("ix_artifact_worktree"), table_name="artifact")
    op.drop_index(op.f("ix_artifact_run"), table_name="artifact")
    op.drop_index(op.f("ix_artifact_project"), table_name="artifact")
    op.drop_table("artifact")
    op.drop_index("run_worktree_started", table_name="run")
    op.drop_index("run_project_started", table_name="run")
    op.drop_index(op.f("ix_run_status"), table_name="run")
    op.drop_index(op.f("ix_run_environment"), table_name="run")
    op.drop_table("run")
    op.drop_table("revision")
    op.drop_table("partition_result")
    op.drop_index("scenario_run_started", table_name="scenario_run")
    op.drop_index("scenario_run_delivery", table_name="scenario_run")
    op.drop_index(op.f("ix_scenario_run_status"), table_name="scenario_run")
    op.drop_table("scenario_run")
    op.drop_index(op.f("ix_scenario_project"), table_name="scenario")
    op.drop_table("scenario")
    op.drop_index(op.f("ix_job_project"), table_name="job")
    op.drop_table("job")
    op.drop_index(op.f("ix_conflict_worktree"), table_name="conflict")
    op.drop_table("conflict")
    op.drop_index(op.f("ix_worktree_project"), table_name="worktree")
    op.drop_table("worktree")
    op.drop_table("ssh_key")
    op.drop_index(op.f("ix_session_user"), table_name="session")
    op.drop_index(op.f("ix_session_expires"), table_name="session")
    op.drop_table("session")
    op.drop_index(op.f("ix_project_member_user"), table_name="project_member")
    op.drop_table("project_member")
    op.drop_index(op.f("ix_project_connection_connection"), table_name="project_connection")
    op.drop_table("project_connection")
    op.drop_table("git_remote")
    op.drop_index(op.f("ix_git_consent_user"), table_name="git_consent")
    op.drop_table("git_consent")
    op.drop_index(op.f("ix_connection_environment_environment"), table_name="connection_environment")
    op.drop_table("connection_environment")
    op.drop_index("assistant_owner_updated", table_name="assistant_conversation")
    op.drop_table("assistant_conversation")
    op.drop_index(op.f("ix_api_token_user"), table_name="api_token")
    op.drop_table("api_token")
    op.drop_table("user")
    op.drop_table("setting")
    op.drop_table("project")
    op.drop_index(op.f("ix_oidc_transaction_expires"), table_name="oidc_transaction")
    op.drop_table("oidc_transaction")
    op.drop_table("environment")
    op.drop_table("connector")
    op.drop_index(op.f("ix_connection_connector"), table_name="connection")
    op.drop_table("connection")
