"""Drop the tables and columns 0.30.0 no longer used, and store every timestamp as text.

Instances created by 0.30.0 upgrade in place. Released revisions are frozen: this file
never imports application code, whose later versions could change what it does.
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0002_text_timestamps_passwords"
down_revision = "0001_v0_run_approvals"
branch_labels = None
depends_on = None

# Columns that held seconds since the epoch.
EPOCH = {
    "session": ("expires",),
    "api_token": ("created", "expires", "last_used"),
    "job_idempotency": ("expires",),
    "oauth_client": ("created", "fetched", "last_used"),
    "oauth_grant": ("created", "last_used", "expires"),
    "oauth_token": ("expires", "used"),
    "oauth_code": ("expires",),
    "run_approval": ("created", "expires", "decided"),
}
# Text columns written by `datetime.isoformat()`, which leaves out zero microseconds.
ISO = {
    "project": ("created",),
    "run": ("started", "finished"),
    "scenario_run": ("started", "finished"),
    "partition_manifest": ("created",),
    "export_result": ("started",),
    "assistant_conversation": ("updated",),
    "ssh_key": ("created",),
    "git_consent": ("confirmed",),
    "git_remote": ("checked",),
}


def text(instant):
    """ISO 8601 in UTC with microseconds: one width, so text order is time order."""
    return instant.astimezone(UTC).isoformat(timespec="microseconds")


def normalized(value):
    instant = datetime.fromisoformat(value)
    return text(instant if instant.tzinfo else instant.replace(tzinfo=UTC))


def rewrite(table, columns, convert, retype=None):
    """Convert the values of `columns` in Python, and change their type to `retype` meanwhile.

    Values are read before the table is rebuilt for the new type, whose copy casts them in SQL
    (casting a float to text keeps 15 digits), then written back by primary key.
    """
    bind = op.get_bind()
    key = sa.inspect(bind).get_pk_constraint(table)["constrained_columns"]
    target = sa.table(table, *(sa.column(name) for name in (*key, *columns)))
    rows = bind.execute(sa.select(target)).mappings().all()
    if retype is not None:
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.alter_column(column, type_=retype)
    if rows:
        statement = (
            target.update()
            .where(*(target.c[name] == sa.bindparam("key_" + name) for name in key))
            .values({column: sa.bindparam(column) for column in columns})
        )
        values = [
            {
                **{"key_" + name: row[name] for name in key},
                **{c: None if row[c] is None else convert(row[c]) for c in columns},
            }
            for row in rows
        ]
        bind.execute(statement, values)


def upgrade():
    # Pending sign-ins live in a sealed cookie; nothing wrote file revisions.
    op.drop_index(op.f("ix_oidc_transaction_expires"), table_name="oidc_transaction")
    op.drop_table("oidc_transaction")
    op.drop_table("revision")
    # Conversations follow their author: 0.30.0 stored no project, worktree or branch.
    with op.batch_alter_table("assistant_conversation") as batch:
        batch.drop_column("project")
        batch.drop_column("worktree")
        batch.drop_column("branch")
    for table, columns in EPOCH.items():
        rewrite(table, columns, lambda value: text(datetime.fromtimestamp(value, UTC)), sa.String())
    for table, columns in ISO.items():
        rewrite(table, columns, normalized)


def downgrade():
    for table, columns in EPOCH.items():
        rewrite(table, columns, lambda value: datetime.fromisoformat(value).timestamp(), sa.Float())
    with op.batch_alter_table("assistant_conversation") as batch:
        batch.add_column(sa.Column("project", sa.String(), nullable=True))
        batch.add_column(sa.Column("branch", sa.String(), nullable=False, server_default=""))
        batch.add_column(sa.Column("worktree", sa.String(), nullable=False, server_default=""))
        # Batch operations need a name; 0001 left this key unnamed.
        batch.create_foreign_key(
            "assistant_conversation_project", "project", ["project"], ["id"], ondelete="CASCADE"
        )
    with op.batch_alter_table("assistant_conversation") as batch:
        batch.alter_column("branch", server_default=None)
        batch.alter_column("worktree", server_default=None)
    op.create_table(
        "revision",
        sa.Column("worktree", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["worktree"], ["worktree.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("worktree", "revision"),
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
