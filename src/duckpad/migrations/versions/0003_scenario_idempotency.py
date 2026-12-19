"""Remember the keys that admitted scenario runs in their own table, like Job idempotency keys.

A webhook `Webhook-Id` was kept in the `delivery` column of its run, so only as long as the run.
The keys of accepted deliveries younger than seven days move to `scenario_idempotency`, with the
hash of the body that 1.0 compares; older ones had expired.

Released revisions are frozen: this file never imports application code, whose later versions
could change what it does.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import op

revision = "0003_scenario_idempotency"
down_revision = "0002_text_timestamps_passwords"
branch_labels = None
depends_on = None

RETENTION = timedelta(days=7)
RUN = sa.table(
    "scenario_run",
    sa.column("id"),
    sa.column("scenario"),
    sa.column("status"),
    sa.column("started"),
    sa.column("delivery"),
    sa.column("snapshot", sa.JSON()),
)
KEY = sa.table(
    "scenario_idempotency",
    sa.column("scenario"),
    sa.column("source"),
    sa.column("key"),
    sa.column("request_hash"),
    sa.column("run"),
    sa.column("expires"),
)


def text(instant):
    """ISO 8601 in UTC with microseconds, as every stored timestamp."""
    return instant.astimezone(UTC).isoformat(timespec="microseconds")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def upgrade():
    op.create_table(
        "scenario_idempotency",
        sa.Column("scenario", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("run", sa.String(), nullable=False),
        sa.Column("expires", sa.String(), nullable=False),
        sa.CheckConstraint("source IN ('api', 'webhook')", name="scenario_idempotency_source"),
        sa.ForeignKeyConstraint(["scenario"], ["scenario.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run"], ["scenario_run.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("scenario", "source", "key"),
    )
    op.create_index(
        op.f("ix_scenario_idempotency_expires"), "scenario_idempotency", ["expires"], unique=False
    )
    bind = op.get_bind()
    current = datetime.now(UTC)
    accepted = bind.execute(
        sa.select(RUN.c.id, RUN.c.scenario, RUN.c.started, RUN.c.delivery, RUN.c.snapshot).where(
            RUN.c.delivery.is_not(None), RUN.c.status != "rejected"
        )
    ).all()
    keys = []
    for identity, scenario, started, delivery, snapshot in accepted:
        expires = datetime.fromisoformat(started) + RETENTION
        if expires <= current:
            continue
        # The body of a delivery held its launch values, which the run recorded as they came.
        body = {"parameters": snapshot.get("parameters") or {}}
        keys.append(
            {
                "scenario": scenario,
                "source": "webhook",
                "key": digest(delivery),
                "request_hash": digest(json.dumps(body, sort_keys=True, separators=(",", ":"))),
                "run": identity,
                "expires": text(expires),
            }
        )
    if keys:
        bind.execute(KEY.insert(), keys)
    op.drop_index("scenario_run_delivery", table_name="scenario_run")
    with op.batch_alter_table("scenario_run") as batch:
        batch.drop_column("delivery")


def downgrade():
    with op.batch_alter_table("scenario_run") as batch:
        batch.add_column(sa.Column("delivery", sa.String(), nullable=True))
    op.create_index("scenario_run_delivery", "scenario_run", ["scenario", "delivery"], unique=False)
    # Webhook triggers kept the delivery identifier; 0.30.0 knows no launch through the API.
    op.execute("UPDATE scenario_run SET delivery = json_extract(snapshot, '$.trigger.delivery')")
    op.execute(
        "UPDATE scenario_run SET snapshot = json_set(snapshot, '$.trigger', json('{\"source\":\"manual\"}')) "
        "WHERE json_extract(snapshot, '$.trigger.source') = 'api'"
    )
    op.drop_index(op.f("ix_scenario_idempotency_expires"), table_name="scenario_idempotency")
    op.drop_table("scenario_idempotency")
