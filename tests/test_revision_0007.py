"""Revision 0007 lets API tokens open only the catalog tools."""

import sqlite3
from contextlib import closing

import pytest
from alembic import command
from test_revision_0002 import migrate

from duckpad.migrations import configuration, migration_connection
from duckpad.paths import InstancePaths
from duckpad.store import metadata_engine

PREVIOUS = "0006_published_datasets"
CURRENT = "0007_catalog_tokens"
SCOPES = ("full", "agent", "catalog")


def execute(path, statement, *values):
    with closing(sqlite3.connect(path)) as connection, connection:
        return connection.execute(statement, values).fetchall()


def add_token(path, scope):
    execute(
        path,
        "INSERT INTO api_token (id, user, hash, name, scope, created) VALUES (?, 'admin', ?, ?, ?, '2026-12-01')",
        *(scope,) * 4,
    )


def tokens(path):
    return {scope for (scope,) in execute(path, "SELECT scope FROM api_token")}


def test_catalog_tokens_and_apps_never_outlive_a_downgrade(tmp_path):
    path = InstancePaths(tmp_path).database
    migrate(path, PREVIOUS)
    execute(
        path,
        "INSERT INTO user (id, username, username_key, role, active, service, description, password_hash, "
        "session_version) VALUES ('admin', 'admin', 'admin', 'admin', 1, 0, '', 'hash', 0)",
    )
    for scope in SCOPES[:2]:
        add_token(path, scope)
    with pytest.raises(sqlite3.IntegrityError):
        add_token(path, "catalog")
    migrate(path, CURRENT)
    assert tokens(path) == {"full", "agent"}
    add_token(path, "catalog")
    with pytest.raises(sqlite3.IntegrityError):
        add_token(path, "admin")
    for scope in ("agent offline_access", "catalog", "catalog offline_access"):
        execute(
            path,
            "INSERT INTO oauth_client (id, name, redirect_uris, auth_method, document, created, last_used) "
            "VALUES (?, 'App', '[]', 'none', 0, '2026-12-01', '2026-12-01')",
            scope,
        )
        execute(
            path,
            "INSERT INTO oauth_grant (id, user, client, scope, resource, created, expires) "
            "VALUES (?1, 'admin', ?1, ?1, 'r', '2026-12-01', '2027-12-01')",
            scope,
        )
        execute(
            path,
            "INSERT INTO oauth_token (id, \"grant\", kind, expires) VALUES (?1, ?1, 'access', '2027-12-01')",
            scope,
        )
    engine = metadata_engine(path)
    try:
        with migration_connection(engine) as connection:
            command.downgrade(configuration(connection), PREVIOUS)
    finally:
        engine.dispose()
    # An earlier release ignores the scope of an app: this one would have opened every agent tool.
    assert execute(path, "SELECT scope FROM oauth_grant") == [("agent offline_access",)]
    assert execute(path, 'SELECT "grant" FROM oauth_token') == [("agent offline_access",)]
    assert tokens(path) == {"full", "agent"}
    with pytest.raises(sqlite3.IntegrityError):
        add_token(path, "catalog")
