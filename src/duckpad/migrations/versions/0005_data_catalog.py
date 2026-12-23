"""Add catalog environment flag and cached connection schemas for the Data Catalog.

One environment at a time feeds the catalog (`feeds_catalog`, enforced by a partial unique
index). Existing instances enable it on `prod` when that environment exists; otherwise no
environment is chosen and the Catalog page prompts an administrator to select one.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_data_catalog"
down_revision = "0004_shared_descriptions"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("environment") as batch:
        batch.add_column(
            sa.Column(
                "feeds_catalog",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
    with op.batch_alter_table("environment") as batch:
        batch.alter_column("feeds_catalog", server_default=None)

    op.execute("UPDATE environment SET feeds_catalog = 1 WHERE id = 'prod'")
    op.create_index(
        "environment_feeds_catalog_unique",
        "environment",
        ["feeds_catalog"],
        unique=True,
        sqlite_where=sa.text("feeds_catalog = 1"),
    )

    op.create_table(
        "catalog_connection_state",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("refreshed_at", sa.String(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("last_error_at", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment"], ["environment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("connection", "environment"),
    )
    op.create_index(
        op.f("ix_catalog_connection_state_environment"),
        "catalog_connection_state",
        ["environment"],
        unique=False,
    )

    op.create_table(
        "catalog_table",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("schema_name", sa.String(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("is_view", sa.Boolean(), nullable=False),
        sa.Column("observed_at", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment"], ["environment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("connection", "environment", "schema_name", "table_name"),
    )
    op.create_index(
        op.f("ix_catalog_table_environment"),
        "catalog_table",
        ["environment"],
        unique=False,
    )

    op.create_table(
        "catalog_column",
        sa.Column("connection", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("resource_kind", sa.String(), nullable=False),
        sa.Column("schema_name", sa.String(), nullable=False),
        sa.Column("resource_name", sa.String(), nullable=False),
        sa.Column("column_name", sa.String(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("data_type", sa.String(), nullable=False),
        sa.Column("observed_at", sa.String(), nullable=False),
        sa.CheckConstraint("resource_kind IN ('table', 'file')", name="catalog_column_resource_kind"),
        sa.ForeignKeyConstraint(["connection"], ["connection.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment"], ["environment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(
            "connection",
            "environment",
            "resource_kind",
            "schema_name",
            "resource_name",
            "column_name",
        ),
    )
    op.create_index(
        op.f("ix_catalog_column_environment"),
        "catalog_column",
        ["environment"],
        unique=False,
    )
    op.create_index(
        "catalog_column_resource_order",
        "catalog_column",
        ["connection", "environment", "resource_kind", "schema_name", "resource_name", "ordinal"],
        unique=False,
    )


def downgrade():
    op.drop_index("catalog_column_resource_order", table_name="catalog_column")
    op.drop_index(op.f("ix_catalog_column_environment"), table_name="catalog_column")
    op.drop_table("catalog_column")
    op.drop_index(op.f("ix_catalog_table_environment"), table_name="catalog_table")
    op.drop_table("catalog_table")
    op.drop_index(op.f("ix_catalog_connection_state_environment"), table_name="catalog_connection_state")
    op.drop_table("catalog_connection_state")
    op.drop_index("environment_feeds_catalog_unique", table_name="environment")
    with op.batch_alter_table("environment") as batch:
        batch.drop_column("feeds_catalog")
