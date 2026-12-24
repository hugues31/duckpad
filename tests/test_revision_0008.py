"""Revision 0008 adds the answers of verified questions, deleted with their dataset."""

import json
import sqlite3
from contextlib import closing

from alembic import command
from test_revision_0002 import migrate

from duckpad.migrations import configuration, migration_connection
from duckpad.paths import InstancePaths
from duckpad.store import Store, metadata_engine


def execute(path, statement, *values, keys=True):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(f"PRAGMA foreign_keys = {'ON' if keys else 'OFF'}")
        return connection.execute(statement, values).fetchall()


def test_answers_belong_to_their_dataset(tmp_path):
    path = InstancePaths(tmp_path).database
    migrate(path, "0007_catalog_tokens")
    execute(
        path,
        "INSERT INTO project (id, name, main, created) VALUES ('p', 'Sales', 'main', '2026-12-01')",
        keys=False,
    )
    execute(
        path,
        "INSERT INTO worktree (id, project, branch, path, read_only) VALUES ('main', 'p', 'main', 'p', 0)",
    )
    execute(
        path,
        "INSERT INTO published_dataset (id, project, node, port, name, access, shown, hidden, created, revision) "
        "VALUES ('sales', 'p', 'sales', 'result', 'Sales', 'members', '[]', '[]', '2026-12-01', 'r')",
    )
    migrate(path, "0008_verified_answers")
    store = Store(tmp_path)
    state = {"status": "answered", "same": None, "signature": "s"}
    store.put_verified_answer(
        "sales", "q", state=state, read={"sales": ["region"]}, reference={"rows": [[1]]}
    )
    assert store.verified_answers() == {"sales": {"q": {**state, "read": {"sales": ["region"]}}}}
    assert store.verified_reference("sales", "q") == {"rows": [[1]]}
    store.close()
    [(kept,)] = execute(path, "SELECT reference FROM verified_answer")
    assert json.loads(kept) == {"rows": [[1]]}
    execute(path, "DELETE FROM published_dataset")
    assert not execute(path, "SELECT * FROM verified_answer")
    engine = metadata_engine(path)
    try:
        with migration_connection(engine) as connection:
            command.downgrade(configuration(connection), "0007_catalog_tokens")
    finally:
        engine.dispose()
    assert not execute(path, "SELECT name FROM sqlite_master WHERE name = 'verified_answer'")
