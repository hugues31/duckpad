"""Drop the tables and columns 0.30.0 no longer used.

Instances created by 0.30.0 upgrade in place. Released revisions are frozen: this file
never imports application code, whose later versions could change what it does.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_text_timestamps_passwords"
down_revision = "0001_v0_run_approvals"
branch_labels = None
depends_on = None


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


def downgrade():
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
