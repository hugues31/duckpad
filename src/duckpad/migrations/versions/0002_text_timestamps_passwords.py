"""Drop the tables and columns 0.30.0 no longer used, store every timestamp as text and
passwords as hashes that name their parameters.

Instances created by 0.30.0 upgrade in place. Released revisions are frozen: this file
never imports application code, whose later versions could change what it does.
"""

import base64
import re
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


# 0.30.0 stored a salt and a 64-byte scrypt key in hexadecimal, derived with N=2**14, r=8, p=1.
RELEASED_HASH = re.compile(r"\$scrypt\$ln=14,r=8,p=1\$([A-Za-z0-9+/]+)\$([A-Za-z0-9+/]+)")
RELEASED_CREDENTIALS = (
    "(service = 0 AND ((oidc_issuer IS NULL AND oidc_subject IS NULL AND salt IS NOT NULL AND hash IS NOT NULL) "
    "OR (oidc_issuer IS NOT NULL AND oidc_subject IS NOT NULL AND salt IS NULL AND hash IS NULL))) "
    "OR (service = 1 AND role = 'member' AND oidc_issuer IS NULL AND oidc_subject IS NULL AND salt IS NULL "
    "AND hash IS NULL)"
)
CREDENTIALS = (
    "(service = 0 AND ((oidc_issuer IS NULL AND oidc_subject IS NULL AND password_hash IS NOT NULL) "
    "OR (oidc_issuer IS NOT NULL AND oidc_subject IS NOT NULL AND password_hash IS NULL))) "
    "OR (service = 1 AND role = 'member' AND oidc_issuer IS NULL AND oidc_subject IS NULL "
    "AND password_hash IS NULL)"
)
USER = sa.table(
    "user",
    sa.column("id"),
    sa.column("username"),
    sa.column("oidc_issuer"),
    sa.column("salt"),
    sa.column("hash"),
    sa.column("password_hash"),
)
SESSION = sa.table("session", sa.column("id"), sa.column("user"), sa.column("credential"))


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


def b64(data):
    return base64.b64encode(data).decode().rstrip("=")


def unb64(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), validate=True)


def upgrade_passwords():
    """Store each password hash with its parameters, and bind sessions to the account alone.

    0.30.0 bound the session of a local account to its password hash. Since `session_version`
    changes with the password, sessions a different hash had already ended are deleted and
    the others stay valid.
    """
    stale = (
        sa.select(SESSION.c.id)
        .join(USER, USER.c.id == SESSION.c.user)
        .where(USER.c.oidc_issuer.is_(None), SESSION.c.credential.is_distinct_from(USER.c.hash))
    )
    op.execute(SESSION.delete().where(SESSION.c.id.in_(stale)))
    with op.batch_alter_table("session") as batch:
        batch.drop_column("credential")
    with op.batch_alter_table("user") as batch:
        batch.add_column(sa.Column("password_hash", sa.String(), nullable=True))
    bind = op.get_bind()
    local = bind.execute(sa.select(USER.c.id, USER.c.salt, USER.c.hash).where(USER.c.salt.is_not(None))).all()
    for identity, salt, key in local:
        encoded = f"$scrypt$ln=14,r=8,p=1${b64(bytes.fromhex(salt))}${b64(bytes.fromhex(key))}"
        bind.execute(USER.update().where(USER.c.id == identity).values(password_hash=encoded))
    with op.batch_alter_table("user") as batch:
        batch.drop_constraint("user_credentials", type_="check")
        batch.drop_column("salt")
        batch.drop_column("hash")
        batch.create_check_constraint("user_credentials", CREDENTIALS)


def downgrade_passwords():
    """Restore the 0.30.0 hexadecimal form, which only holds hashes made with its parameters."""
    with op.batch_alter_table("user") as batch:
        batch.add_column(sa.Column("salt", sa.String(), nullable=True))
        batch.add_column(sa.Column("hash", sa.String(), nullable=True))
    bind = op.get_bind()
    refused = []
    local = USER.c.password_hash.is_not(None)
    for identity, username, encoded in bind.execute(
        sa.select(USER.c.id, USER.c.username, USER.c.password_hash).where(local)
    ):
        match = RELEASED_HASH.fullmatch(encoded)
        if not match or len(unb64(match[2])) != 64:
            refused.append(username)
            continue
        salt, key = (unb64(value).hex() for value in match.groups())
        bind.execute(USER.update().where(USER.c.id == identity).values(salt=salt, hash=key))
    if refused:
        raise RuntimeError(
            "0.30.0 cannot verify the passwords of these accounts, hashed since with other parameters: "
            + ", ".join(sorted(refused))
        )
    with op.batch_alter_table("user") as batch:
        batch.drop_constraint("user_credentials", type_="check")
        batch.drop_column("password_hash")
        batch.create_check_constraint("user_credentials", RELEASED_CREDENTIALS)
    with op.batch_alter_table("session") as batch:
        batch.add_column(sa.Column("credential", sa.String(), nullable=True))
    owner = sa.select(USER.c.hash).where(USER.c.id == SESSION.c.user).scalar_subquery()
    op.execute(SESSION.update().values(credential=owner))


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
    upgrade_passwords()


def downgrade():
    downgrade_passwords()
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
