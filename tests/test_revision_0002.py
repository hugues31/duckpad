"""Revision 0002 upgrades the database of a 0.30.0 instance in place, without losing data."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect
from sqlmodel import SQLModel

from duckpad.auth import session_key
from duckpad.migrations import configuration, migration_connection
from duckpad.paths import InstancePaths
from duckpad.store import Store, metadata_engine

RELEASED = "0001_v0_run_approvals"
# An instant with microseconds, stored by 0.30.0 as seconds since the epoch.
LATER = datetime(2099, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
EARLIER = datetime(2026, 12, 1, 8, 0, 0, 250000, tzinfo=UTC)


def migrate(path, target):
    engine = metadata_engine(path)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(configuration(connection), target)
    finally:
        engine.dispose()


def released_instance(home):
    """A database at the 0.30.0 revision, with rows as 0.30.0 wrote them."""
    home.mkdir()
    path = InstancePaths(home).database
    migrate(path, RELEASED)
    later, earlier = LATER.timestamp(), EARLIER.timestamp()
    rows = {
        "user": [
            {
                "id": "admin",
                "username": "admin",
                "username_key": "admin",
                "role": "admin",
                "active": 1,
                "service": 0,
                "description": "",
                "salt": "00" * 32,
                "hash": "11" * 64,
                "session_version": 0,
            },
        ],
        "session": [
            {
                "id": session_key("valid"),
                "user": "admin",
                "expires": later,
                "version": 0,
                "credential": "11" * 64,
            },
        ],
        "api_token": [
            {
                "id": "token_1",
                "user": "admin",
                "hash": "hash",
                "name": "Nightly",
                "scope": "full",
                "created": earlier,
                "expires": None,
                "last_used": later,
            },
        ],
        "project": [{"id": "sales", "name": "Sales", "main": "main", "created": "2026-01-02T03:04:05+00:00"}],
        "worktree": [
            {"id": "main", "project": "sales", "branch": "main", "path": "/projects/sales", "read_only": 0}
        ],
        "run": [
            {
                "id": "run_1",
                "project": "sales",
                "worktree": "main",
                "environment": "dev",
                "status": "success",
                "started": "2026-01-02T05:04:05+02:00",
                "finished": "2026-01-02T03:04:06.250000+00:00",
                "duration": 1.25,
                "snapshot": "{}",
            },
        ],
        "job": [
            {
                "id": "nightly",
                "project": "sales",
                "worktree": "main",
                "name": "Nightly",
                "description": "",
                "environment": "dev",
                "target": "{}",
                "versions": "[]",
                "revision": "r1",
            },
        ],
        "job_idempotency": [
            {"job": "nightly", "key": "k", "request_hash": "h", "run": "run_1", "expires": later}
        ],
        "assistant_conversation": [
            {
                "id": "chat_1",
                "user": "admin",
                "project": None,
                "branch": "",
                "worktree": "",
                "title": "Chat",
                "updated": "2026-01-02T03:04:05.000001+00:00",
                "allow_data": 0,
                "messages": "[]",
                "turns": "[]",
            },
        ],
        "oauth_client": [
            {
                "id": "oauth_client_1",
                "name": "App",
                "redirect_uris": '["https://app.example/cb"]',
                "auth_method": "none",
                "document": 0,
                "created": earlier,
                "fetched": None,
                "last_used": earlier,
            },
        ],
        "oauth_grant": [
            {
                "id": "oauth_grant_1",
                "user": "admin",
                "client": "oauth_client_1",
                "scope": "agent",
                "resource": "https://duckpad.example",
                "created": earlier,
                "last_used": None,
                "expires": later,
            },
        ],
        "oauth_token": [
            {
                "id": "oauth_token_1",
                "grant": "oauth_grant_1",
                "kind": "refresh",
                "expires": later,
                "used": earlier,
            }
        ],
        "run_approval": [
            {
                "id": "approval_1",
                "worktree": "main",
                "branch": "main",
                "commit": "c",
                "requester": "admin",
                "owner": "token:x",
                "token_name": "Agent",
                "plan": "{}",
                "created": earlier,
                "expires": later,
                "decision": 1,
                "reviewer": "admin",
                "decided": earlier,
                "consumed": 0,
            },
        ],
        "revision": [{"worktree": "main", "revision": "r1", "files": "{}"}],
        "oidc_transaction": [
            {
                "id": "t",
                "browser": "b",
                "nonce": "n",
                "verifier": "v",
                "revision": "r",
                "provider": "{}",
                "expires": later,
            },
        ],
    }
    with closing(sqlite3.connect(path)) as connection, connection:
        for table, records in rows.items():
            for record in records:
                columns = ", ".join(f'"{name}"' for name in record)
                marks = ", ".join("?" for _ in record)
                connection.execute(
                    f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', list(record.values())
                )
    return path


@pytest.fixture
def upgraded(tmp_path):
    home = tmp_path / "instance"
    released_instance(home)
    store = Store(home)
    yield store
    store.close()


def column(store, table, name, key="id"):
    with closing(sqlite3.connect(store.paths.database)) as connection:
        return dict(connection.execute(f'SELECT "{key}", "{name}" FROM "{table}"').fetchall())


def test_epoch_seconds_become_text_to_the_microsecond(upgraded):
    later, earlier = "2099-01-02T03:04:05.678901+00:00", "2026-12-01T08:00:00.250000+00:00"
    token = upgraded.get("api_token", "token_1")
    assert (token["created"], token["expires"], token["last_used"]) == (earlier, None, later)
    assert upgraded.get("session", session_key("valid"))["expires"] == later
    assert column(upgraded, "job_idempotency", "expires", "key") == {"k": later}
    client = upgraded.get("oauth_client", "oauth_client_1")
    assert (client["created"], client["fetched"], client["last_used"]) == (earlier, None, earlier)
    grant = upgraded.get("oauth_grant", "oauth_grant_1")
    assert (grant["created"], grant["last_used"], grant["expires"]) == (earlier, None, later)
    token = upgraded.get("oauth_token", "oauth_token_1")
    assert (token["expires"], token["used"]) == (later, earlier)
    approval = upgraded.get("run_approval", "approval_1")
    assert (approval["created"], approval["expires"], approval["decided"]) == (earlier, later, earlier)


def test_text_timestamps_get_one_width_in_utc(upgraded):
    run = upgraded.get("run", "run_1")
    assert (run["started"], run["finished"]) == (
        "2026-01-02T03:04:05.000000+00:00",
        "2026-01-02T03:04:06.250000+00:00",
    )
    assert upgraded.get("project", "sales")["created"] == "2026-01-02T03:04:05.000000+00:00"
    assert upgraded.get("assistant_conversation", "chat_1")["updated"] == "2026-01-02T03:04:05.000001+00:00"


def test_unused_tables_and_columns_are_dropped(upgraded):
    tables = set(inspect(upgraded.engine).get_table_names())
    assert {"revision", "oidc_transaction"}.isdisjoint(tables)
    conversation = upgraded.get("assistant_conversation", "chat_1")
    assert {"project", "worktree", "branch"}.isdisjoint(conversation)
    assert conversation["title"] == "Chat"


def schema(engine):
    """Every table's columns, keys, indexes and constraints, as SQLite reports them."""
    reader = inspect(engine)
    return {
        table: {
            "columns": sorted(
                (c["name"], str(c["type"]), c["nullable"], c.get("default"))
                for c in reader.get_columns(table)
            ),
            "primary key": reader.get_pk_constraint(table)["constrained_columns"],
            "foreign keys": sorted(
                (
                    f["constrained_columns"],
                    f["referred_table"],
                    f["referred_columns"],
                    sorted(f["options"].items()),
                )
                for f in reader.get_foreign_keys(table)
            ),
            "unique": sorted(
                (str(u["name"]), u["column_names"]) for u in reader.get_unique_constraints(table)
            ),
            "indexes": sorted(
                (str(i["name"]), i["column_names"], i["unique"]) for i in reader.get_indexes(table)
            ),
            "checks": sorted(
                (c["name"], " ".join(c["sqltext"].split())) for c in reader.get_check_constraints(table)
            ),
        }
        for table in reader.get_table_names()
        if table != "alembic_version"
    }


def described(path):
    engine = metadata_engine(path)
    try:
        return schema(engine)
    finally:
        engine.dispose()


def test_the_upgraded_schema_is_the_models_and_the_downgrade_restores_the_release(tmp_path):
    """Unlike Alembic's comparison, this also checks CHECK constraints and foreign key actions."""
    upgraded, released = tmp_path / "upgraded.sqlite", tmp_path / "released.sqlite"
    migrate(upgraded, "head")
    migrate(released, RELEASED)
    models = create_engine("sqlite://")
    SQLModel.metadata.create_all(models)
    assert described(upgraded) == schema(models)
    engine = metadata_engine(upgraded)
    try:
        with migration_connection(engine) as connection:
            command.downgrade(configuration(connection), RELEASED)
    finally:
        engine.dispose()
    assert described(upgraded) == described(released)


def test_the_downgrade_restores_the_released_values(tmp_path):
    home = tmp_path / "instance"
    path = released_instance(home)
    with closing(sqlite3.connect(path)) as connection:
        before = {
            table: connection.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()
            for table in ("api_token", "run_approval", "oauth_token")
        }
    migrate(path, "head")
    engine = metadata_engine(path)
    try:
        with migration_connection(engine) as connection:
            command.downgrade(configuration(connection), RELEASED)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(path)) as connection:
        after = {
            table: connection.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall() for table in before
        }
    assert after == before
