"""Store shared resource descriptions, their edit history, cached database comments, and connection edit policy.

Shared descriptions belong to their connection and cascade on connection deletion. Cached
database comments are scoped per connection and environment so pages never query external
databases directly.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_shared_descriptions"
down_revision = "0003_scenario_idempotency"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("connection") as batch:
        batch.add_column(
            sa.Column(
                "description_editors",
                sa.String(),
                nullable=False,
                server_default="editors",
            )
        )
        batch.create_check_constraint(
            "connection_description_editors",
            "description_editors IN ('editors', 'admins')",
        )
    with op.batch_alter_table("connection") as batch:
        batch.alter_column("description_editors", server_default=None)

    op.create_table(
        "shared_description",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("resource_kind", sa.String(), nullable=False),
        sa.Column("schema_name", sa.String(), nullable=False),
        sa.Column("resource_name", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("column_name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("updated_by_name", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("resource_kind IN ('table', 'file')", name="shared_description_resource_kind"),
        sa.CheckConstraint("target_kind IN ('resource', 'column')", name="shared_description_target_kind"),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint(
            "connection",
            "resource_kind",
            "schema_name",
            "resource_name",
            "target_kind",
            "column_name",
        ),
    )

    op.create_table(
        "shared_description_history",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("resource_kind", sa.String(), nullable=False),
        sa.Column("schema_name", sa.String(), nullable=False),
        sa.Column("resource_name", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("column_name", sa.String(), nullable=False),
        sa.Column("previous_description", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("author_id", sa.String(), nullable=True),
        sa.Column("author_name", sa.String(), nullable=False),
        sa.Column("changed_at", sa.String(), nullable=False),
        sa.CheckConstraint(
            "resource_kind IN ('table', 'file')", name="shared_description_history_resource_kind"
        ),
        sa.CheckConstraint(
            "target_kind IN ('resource', 'column')", name="shared_description_history_target_kind"
        ),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_shared_description_history_connection"),
        "shared_description_history",
        ["connection"],
        unique=False,
    )
    op.create_index(
        "shared_description_history_lookup",
        "shared_description_history",
        ["connection", "resource_kind", "schema_name", "resource_name", "changed_at"],
        unique=False,
    )

    op.create_table(
        "database_comment",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("schema_name", sa.String(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("column_name", sa.String(), nullable=False),
        sa.Column("comment", sa.String(), nullable=False),
        sa.Column("observed_at", sa.String(), nullable=False),
        sa.CheckConstraint("target_kind IN ('resource', 'column')", name="database_comment_target_kind"),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment"], ["environment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(
            "connection",
            "environment",
            "schema_name",
            "table_name",
            "target_kind",
            "column_name",
        ),
    )
    op.create_index(
        op.f("ix_database_comment_environment"),
        "database_comment",
        ["environment"],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f("ix_database_comment_environment"), table_name="database_comment")
    op.drop_table("database_comment")
    op.drop_index("shared_description_history_lookup", table_name="shared_description_history")
    op.drop_index(op.f("ix_shared_description_history_connection"), table_name="shared_description_history")
    op.drop_table("shared_description_history")
    op.drop_table("shared_description")
    with op.batch_alter_table("connection") as batch:
        batch.drop_constraint("connection_description_editors", type_="check")
        batch.drop_column("description_editors")
