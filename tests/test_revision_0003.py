"""Revision 0003 moves the delivery identifiers of scenario runs into their own key table."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from alembic import command
from test_revision_0002 import RELEASED, migrate, released_instance

from duckpad.migrations import configuration, migration_connection
from duckpad.store import Store, metadata_engine

PREVIOUS = "0002_text_timestamps_passwords"


def instant(days):
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="microseconds")


def scenario_runs(path):
    """Scenario runs as 0.30.0 recorded them: the delivery of a webhook in its own column."""
    runs = [
        ("scn_recent", "success", 1, "d-recent", {"source": "webhook", "delivery": "d-recent"}),
        ("scn_old", "success", 8, "d-old", {"source": "webhook", "delivery": "d-old"}),
        ("scn_refused", "rejected", 1, "d-refused", {"source": "webhook", "delivery": "d-refused"}),
        ("scn_manual", "success", 1, None, {"source": "manual"}),
    ]
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO scenario (id, project, name, description, enabled, steps, parameters, schedules, "
            "webhook, notifications, revision) VALUES ('nightly', 'sales', 'Nightly', '', 1, '[]', '[]', "
            "'[]', 1, '[]', 'r1')"
        )
        for identity, status, days, delivery, trigger in runs:
            snapshot = {"trigger": trigger, "parameters": {"amount": 3}, "steps": []}
            connection.execute(
                "INSERT INTO scenario_run (id, scenario, status, started, finished, delivery, snapshot) "
                "VALUES (?, 'nightly', ?, ?, NULL, ?, ?)",
                (identity, status, instant(days), delivery, json.dumps(snapshot)),
            )


def rows(path, query):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(query).fetchall()


def test_recent_accepted_deliveries_become_keys_that_replay_the_same_body(tmp_path):
    home = tmp_path / "instance"
    path = released_instance(home)
    scenario_runs(path)
    store = Store(home)
    try:
        body = {"parameters": {"amount": 3}}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        key = store.scenario_launch("nightly", "webhook", hashlib.sha256(b"d-recent").hexdigest())
        assert key["run"] == "scn_recent" and key["request_hash"] == digest
        started = datetime.fromisoformat(store.get("scenario_run", "scn_recent")["started"])
        assert datetime.fromisoformat(key["expires"]) == started + timedelta(days=7)
        assert "delivery" not in store.get("scenario_run", "scn_recent")
        # The old delivery had expired; a refused one never admitted a run.
        assert rows(path, "SELECT run FROM scenario_idempotency") == [("scn_recent",)]
        assert store.rejected_delivery("nightly", "d-refused")["id"] == "scn_refused"
        assert store.rejected_delivery("nightly", "d-recent") is None
    finally:
        store.close()


def test_the_downgrade_restores_delivery_identifiers(tmp_path):
    home = tmp_path / "instance"
    path = released_instance(home)
    scenario_runs(path)
    migrate(path, "head")
    store = Store(home)
    try:
        api = {"source": "api", "client": "airflow", "reference": None}
        store.put("scenario_run", "scn_api", {**store.get("scenario_run", "scn_manual"), "trigger": api})
    finally:
        store.close()
    engine = metadata_engine(path)
    try:
        with migration_connection(engine) as connection:
            command.downgrade(configuration(connection), PREVIOUS)
    finally:
        engine.dispose()
    deliveries = dict(rows(path, "SELECT id, delivery FROM scenario_run"))
    assert deliveries == {
        "scn_recent": "d-recent",
        "scn_old": "d-old",
        "scn_refused": "d-refused",
        "scn_manual": None,
        "scn_api": None,
    }
    # 0.30.0 knows no launch through the API: it reads one as a manual launch.
    (snapshot,) = rows(path, "SELECT snapshot FROM scenario_run WHERE id = 'scn_api'")[0]
    assert json.loads(snapshot)["trigger"] == {"source": "manual"}
    assert "scenario_idempotency" not in {name for (name,) in rows(path, "SELECT name FROM sqlite_master")}
    migrate(path, RELEASED)
