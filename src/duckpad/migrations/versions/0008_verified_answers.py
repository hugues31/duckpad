"""Add the answers of verified questions, which hold data and never reach the project files."""

import sqlalchemy as sa
from alembic import op

revision = "0008_verified_answers"
down_revision = "0007_catalog_tokens"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "verified_answer",
        sa.Column("dataset", sa.String(), nullable=False),
        sa.Column("query", sa.String(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("read", sa.JSON(), nullable=False),
        sa.Column("reference", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["dataset"], ["published_dataset.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("dataset", "query"),
    )


def downgrade():
    # The questions stay in the project files; their answers are computed again.
    op.drop_table("verified_answer")
