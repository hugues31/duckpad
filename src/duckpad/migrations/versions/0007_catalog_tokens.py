"""Let API tokens open only the catalog tools of the agent API (`catalog` scope)."""

from alembic import op

revision = "0007_catalog_tokens"
down_revision = "0006_published_datasets"
branch_labels = None
depends_on = None


def allow(scopes):
    # The rebuilt table keeps its rows, indexes and foreign keys.
    with op.batch_alter_table("api_token") as batch:
        batch.drop_constraint("api_token_scope", type_="check")
        batch.create_check_constraint("api_token_scope", f"scope IN ({scopes})")


def upgrade():
    allow("'full', 'agent', 'catalog'")


def downgrade():
    # Earlier versions refuse these tokens, and would open every agent tool to these apps.
    op.execute("DELETE FROM api_token WHERE scope = 'catalog'")
    catalog = "' ' || scope || ' ' LIKE '% catalog %'"
    op.execute(f"DELETE FROM oauth_code WHERE {catalog}")
    # Foreign keys are off during a migration: nothing cascades.
    op.execute(f'DELETE FROM oauth_token WHERE "grant" IN (SELECT id FROM oauth_grant WHERE {catalog})')
    op.execute(f"DELETE FROM oauth_grant WHERE {catalog}")
    allow("'full', 'agent'")
