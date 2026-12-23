"""Add published datasets: outputs offered to readers, with the copy of the data they read.

The rows of a copy live in one DuckDB file per copy, under `published/` in the instance
directory; this table names the current file and describes the run that produced it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_published_datasets"
down_revision = "0005_data_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "published_dataset",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("port", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("access", sa.String(), nullable=False),
        sa.Column("shown", sa.JSON(), nullable=False),
        sa.Column("hidden", sa.JSON(), nullable=False),
        sa.Column("created", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=True),
        sa.Column("failure", sa.JSON(), nullable=True),
        sa.CheckConstraint("access IN ('members', 'everyone')", name="published_dataset_access"),
        sa.ForeignKeyConstraint(["project"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project", "node", "port", name="published_dataset_output"),
    )


def downgrade():
    op.drop_table("published_dataset")
