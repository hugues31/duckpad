"""Database guarantees independently of HTTP and service validation."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from alembic import command, op
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel

from duckpad.auth import Auth
from duckpad.catalog import Catalog
from duckpad.migrations import configuration, migration_connection
from duckpad.models import LoginSession, ProjectMember, User
from duckpad.projects import Projects
from duckpad.store import Store
from duckpad.util import Problem


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "instance")
    yield instance
    instance.close()


def add_connection(store, identity="files"):
    """Fresh instances have no connection; create a local folder connection in every environment."""
    connection = {
        "name": "Files",
        "connector": "folder",
        "secret_fields": [],
        "environments": {env: {"root": ""} for env in ("dev", "prod")},
    }
    store.put("connection", identity, connection)
    return identity


def test_initial_migration_matches_models_and_survives_restart(store):
    Auth(store)
    catalog = Catalog(store)
    catalog.save_environment(
        {"id": "qa", "label": "QA", "color": "#123456", "confirm_before_run": False}, create=True
    )
    store.put("settings", "arbitrary_config", {"enabled": True, "values": [1, 2]})
    with store.engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), SQLModel.metadata) == []
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
    store.close()
    reopened = Store(store.home)
    try:
        assert Auth(reopened).initial_password is None
        assert Catalog(reopened).environment_names() == ["dev", "prod", "qa"]
        assert reopened.get("settings", "arbitrary_config") == {"enabled": True, "values": [1, 2]}
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "revision",
    [None, "", "0002_artifact_storage", "0001_v0_baseline", "0001_v0_scenarios", "unknown_revision"],
    ids=["unversioned", "empty", "previous_baseline", "replaced_baseline", "scenarios_baseline", "unknown"],
)
def test_unrecognized_database_is_rejected_without_changes(tmp_path, revision):
    path = tmp_path / "instance.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE setting (id TEXT PRIMARY KEY, value JSON NOT NULL)")
        connection.execute("INSERT INTO setting VALUES ('marker', '{\"kept\": true}')")
        if revision is not None:
            connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        if revision:
            connection.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        original = list(connection.iterdump())
    with pytest.raises(Problem, match=r"unsupported schema.*--home <new-directory>"):
        Store(tmp_path)
    with closing(sqlite3.connect(path)) as connection:
        assert list(connection.iterdump()) == original


def test_baseline_initialization_failure_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    def fail_seed(*args, **kwargs):
        raise RuntimeError("seed failure")

    with monkeypatch.context() as patch:
        patch.setattr(op, "bulk_insert", fail_seed)
        with pytest.raises(RuntimeError, match="seed failure"):
            Store(tmp_path)
    with closing(sqlite3.connect(tmp_path / "instance.sqlite")) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    store = Store(tmp_path)
    try:
        assert Catalog(store).environment_names() == ["dev", "prod"]
    finally:
        store.close()


def test_baseline_downgrade_and_recreation(store):
    with migration_connection(store.engine) as connection:
        command.downgrade(configuration(connection), "base")
        assert inspect(connection).get_table_names() == ["alembic_version"]
    with migration_connection(store.engine) as connection:
        command.upgrade(configuration(connection), "head")
        assert compare_metadata(MigrationContext.configure(connection), SQLModel.metadata) == []
    assert Catalog(store).environment_names() == ["dev", "prod"]


def test_schema_constraints_apply_outside_services(store):
    auth = Auth(store)
    admin = store.get("user", "admin")
    with pytest.raises(IntegrityError), store.transaction() as session:
        session.add(
            User(
                id="duplicate",
                username="ADMIN",
                username_key="admin",
                role="member",
                active=True,
                salt=admin["salt"],
                hash=admin["hash"],
            )
        )
    with pytest.raises(IntegrityError), store.transaction() as session:
        session.add(
            User(
                id="bad-role",
                username="other",
                username_key="other",
                role="owner",
                active=True,
                salt=admin["salt"],
                hash=admin["hash"],
            )
        )
    with pytest.raises(IntegrityError), store.transaction() as session:
        session.add(LoginSession(id="orphan", user="missing", version=0, expires=1))
    user = auth.create_user("member", "test-password-123")
    worktree = Projects(store).create("Ownership")
    with pytest.raises(IntegrityError), store.transaction() as session:
        session.add(ProjectMember(project=worktree["project"], user=user["id"], role="owner"))
    assert store.get("session", "orphan") is None


def test_oidc_identity_is_unique_and_credentials_are_exclusive(store):
    value = {
        "username": "sso-one",
        "role": "member",
        "active": True,
        "oidc": {"issuer": "https://identity.example", "subject": "subject"},
    }
    store.put("user", "sso-one", value)
    with pytest.raises(IntegrityError):
        store.put("user", "sso-two", {**value, "username": "sso-two"})
    with pytest.raises(IntegrityError):
        store.put("user", "sso-one", {**value, "salt": "salt", "hash": "hash"})
    assert store.find_oidc_user("https://identity.example", "subject")["id"] == "sso-one"


def test_project_main_and_run_must_belong_to_the_project(store):
    projects = Projects(store)
    first, second = projects.create("First"), projects.create("Second")
    project = store.get("project", first["project"])
    with pytest.raises(IntegrityError):
        store.put("project", project["id"], {**project, "main": second["id"]})
    with pytest.raises(IntegrityError):
        store.put(
            "run",
            "invalid",
            {
                "project": first["project"],
                "worktree": second["id"],
                "environment": "dev",
                "status": "success",
                "started": "2026-01-01",
            },
        )
    with pytest.raises(IntegrityError):
        store.delete("worktree", first["id"])
    assert store.get("worktree", first["id"]) is not None


def test_project_creation_rolls_back_both_rows_on_failure(store, monkeypatch):
    original = store.put

    def fail_worktree(kind, key, value):
        if kind == "worktree":
            raise RuntimeError("Simulated write failure")
        return original(kind, key, value)

    monkeypatch.setattr(store, "put", fail_worktree)
    with pytest.raises(RuntimeError, match="Simulated write failure"):
        Projects(store).create("Rollback")
    assert store.all("project") == []
    assert store.all("worktree") == []


def test_environment_creation_rolls_back_all_connections(store, monkeypatch):
    catalog = Catalog(store)
    add_connection(store)
    original = store.put

    def fail_connection(kind, key, value):
        if kind == "connection":
            raise RuntimeError("Simulated connection failure")
        return original(kind, key, value)

    monkeypatch.setattr(store, "put", fail_connection)
    with pytest.raises(RuntimeError, match="Simulated connection failure"):
        catalog.save_environment(
            {"id": "qa", "label": "QA", "color": "#123456", "confirm_before_run": False}, create=True
        )
    assert catalog.environment_names() == ["dev", "prod"]
    assert "qa" not in store.get("connection", "files")["environments"]


def test_nested_rollback_and_thread_local_sessions(store):
    def rollback():
        with store.transaction():
            store.put("settings", "discarded", 2)
            raise RuntimeError("rollback")

    with store.transaction():
        store.put("settings", "kept", 1)
        with pytest.raises(RuntimeError, match="rollback"):
            rollback()
    assert store.get("settings", "kept") == 1
    assert store.get("settings", "discarded") is None
    barrier = threading.Barrier(4)

    def increment(_):
        barrier.wait(timeout=5)
        sessions = []
        for _ in range(5):
            with store.transaction() as session:
                sessions.append(session)
                store.put("settings", "counter", store.get("settings", "counter", 0) + 1)
        return sessions

    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = [session for batch in pool.map(increment, range(4)) for session in batch]
    assert len({id(session) for session in sessions}) == 20
    assert store.get("settings", "counter") == 20


def synchronous(session):
    return session.connection().exec_driver_sql("PRAGMA synchronous").scalar()


def test_only_a_transaction_that_asks_for_it_commits_without_waiting_for_the_disk(store):
    full, normal = 2, 1
    with store.transaction() as session:
        assert synchronous(session) == full
    with store.transaction(durable=False) as session:
        assert synchronous(session) == normal
        store.put("settings", "progress", 1)
        # A nested operation commits with the outermost one, whatever it asks for.
        with store.transaction() as nested:
            assert synchronous(nested) == normal
    # The pooled connection waits again for the next transaction, also after a failure.
    with store.transaction() as session:
        assert synchronous(session) == full
        with store.transaction(durable=False) as nested:
            assert synchronous(nested) == full
    with pytest.raises(RuntimeError, match="rollback"), store.transaction(durable=False):
        raise RuntimeError("rollback")
    with store.transaction() as session:
        assert synchronous(session) == full
    assert store.get("settings", "progress") == 1
    store.close()
    reopened = Store(store.home)
    try:
        assert reopened.get("settings", "progress") == 1
    finally:
        reopened.close()


def test_json_columns_are_written_compactly_and_read_in_any_layout(store):
    value = {"b": [1, {"name": "Zoé"}], "a": None}
    store.put("settings", "layout", value)
    with closing(sqlite3.connect(store.paths.database)) as connection, connection:
        text = connection.execute("SELECT value FROM setting WHERE id = 'layout'").fetchone()[0]
        assert text == '{"a":null,"b":[1,{"name":"Zoé"}]}'
        # Earlier versions indented these documents.
        connection.execute(
            "UPDATE setting SET value = ? WHERE id = 'layout'",
            ('{\n  "a": null,\n  "b": [\n    1,\n    {\n      "name": "Zoé"\n    }\n  ]\n}',),
        )
    assert store.get("settings", "layout") == value


def test_project_delete_cascades_without_deleting_shared_catalog_or_accounts(store):
    auth = Auth(store)
    user = auth.create_user("member", "test-password-123")
    projects = Projects(store)
    worktree = projects.create("Cascade")
    other = projects.create("Keep")
    project = worktree["project"]
    store.put("access", project, {"members": {user["id"]: "admin"}, "connections": [add_connection(store)]})
    store.put("revision", worktree["id"] + ":revision", {"flow.json": "{}"})
    store.put("conflict", "conflict", {"worktree": worktree["id"], "base": {}})
    store.put("git_remote", project, {"version": "v1", "url": None, "mappings": {}})
    store.put(
        "git_consent",
        f"{project}/{user['id']}",
        {"url": "https://example.com/repo.git", "confirmed": "2026-01-01"},
    )
    store.put(
        "run",
        "run",
        {
            "project": project,
            "worktree": worktree["id"],
            "environment": "dev",
            "status": "success",
            "started": "2026-01-01",
        },
    )
    projects.delete(project)
    for kind in ("revision", "conflict", "git_remote", "git_consent", "run"):
        assert store.all(kind) == []
    assert store.get("project", other["project"])
    assert store.get("user", user["id"])
    assert store.get("connection", "files")
    with store.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM project_member").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT count(*) FROM project_connection").scalar_one() == 0
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []


def test_user_update_does_not_delete_sessions_but_deletion_does(store):
    auth = Auth(store)
    token = auth.login("admin", auth.initial_password)
    user = store.get("user", "admin")
    store.put("user", "admin", {**user, "commit_identity": {"name": "Admin", "email": "admin@example.com"}})
    assert auth.check(token)["id"] == "admin"
    store.delete("user", "admin")
    assert store.all("session") == []


def test_batch_migration_preserves_children_and_rolls_back_on_failure(store):
    auth = Auth(store)
    token = auth.login("admin", auth.initial_password)

    def fail_migration():
        with migration_connection(store.engine) as connection:
            ops = Operations(MigrationContext.configure(connection))
            with ops.batch_alter_table("user", recreate="always") as batch:
                batch.alter_column("username", existing_type=User.__table__.c.username.type)
            assert connection.execute(text("SELECT count(*) FROM session")).scalar_one() == 1
            raise RuntimeError("migration failure")

    with pytest.raises(RuntimeError, match="migration failure"):
        fail_migration()
    assert auth.check(token)["id"] == "admin"
    with store.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert "_alembic_tmp_user" not in inspect(connection).get_table_names()
    with migration_connection(store.engine) as connection:
        command.check(configuration(connection))


@pytest.mark.parametrize("kind", ["user", "project", "worktree", "connection", "environment", "access"])
def test_unknown_fields_are_rejected_without_changing_records(store, kind):
    Auth(store)
    worktree = Projects(store).create("Strict records")
    keys = {
        "user": "admin",
        "project": worktree["project"],
        "worktree": worktree["id"],
        "connection": add_connection(store),
        "environment": "dev",
        "access": worktree["project"],
    }
    key = keys[kind]
    original = store.get(kind, key)
    with pytest.raises(ValueError, match=f"Unknown {kind} fields: new_service_field"):
        store.put(kind, key, {**original, "new_service_field": "must not disappear"})
    assert store.get(kind, key) == original


def test_converted_fields_and_arbitrary_json_snapshots_round_trip(store):
    from datetime import UTC, date, datetime
    from decimal import Decimal

    worktree = Projects(store).create("Snapshots")
    identity = {"issuer": "https://identity.example", "subject": "one"}
    store.put("user", "sso", {"username": "SSO", "role": "member", "active": True, "oidc": identity})
    assert store.get("user", "sso")["oidc"] == identity
    connection = store.get("connection", add_connection(store))
    connection["environments"]["dev"] = {"arbitrary_parameter": "value"}
    store.put("connection", "files", connection)
    assert store.get("connection", "files") == connection
    transaction = {
        "browser": "browser",
        "nonce": "nonce",
        "verifier": "verifier",
        "revision": "revision",
        "metadata": {"custom_provider_field": [1, 2]},
        "expires": 123.0,
    }
    store.put("oidc_transaction", "transaction", transaction)
    assert store.get("oidc_transaction", "transaction") == transaction
    connector = {"id": "custom", "custom_definition_field": {"nested": True}}
    store.put("connector", "custom", connector)
    assert store.get("connector", "custom") == connector
    conflict = {"id": "conflict", "worktree": worktree["id"], "custom_snapshot_field": [1, 2]}
    store.put("conflict", "conflict", conflict)
    assert store.get("conflict", "conflict") == conflict
    snapshot = {
        "amount": Decimal("1.20"),
        "date": date(2026, 1, 2),
        "timestamp": datetime(2026, 1, 2, tzinfo=UTC),
        "bytes": b"\x00\xff",
    }
    store.put(
        "run",
        "run",
        {
            "project": worktree["project"],
            "worktree": worktree["id"],
            "environment": "dev",
            "status": "success",
            "started": "2026-01-01",
            "nodes": {"node": snapshot},
        },
    )
    assert store.get("run", "run")["nodes"]["node"] == {
        "amount": "1.20",
        "date": "2026-01-02",
        "timestamp": "2026-01-02T00:00:00+00:00",
        "bytes": "00ff",
    }
    store.put("settings", "custom", {"arbitrary": [1, 2]})
    store.put("revision", worktree["id"] + ":custom", {"custom.txt": "contents"})
    assert store.get("settings", "custom") == {"arbitrary": [1, 2]}
    assert store.get("revision", worktree["id"] + ":custom") == {"custom.txt": "contents"}


def test_scoped_queries_and_bulk_deletes_leave_other_projects_untouched(store):
    from sqlalchemy import event

    from duckpad.git.credentials import GitCredentials

    Auth(store)
    projects = Projects(store)
    first, second = projects.create("First"), projects.create("Second")
    credentials = GitCredentials(store)
    for tree in (first, second):
        key = tree["id"]
        store.put(
            "conflict",
            key,
            {"worktree": key, "base": {}, "current": {}, "proposal": {"flow.json": "{}"}, "paths": []},
        )
        store.put(
            "run",
            key,
            {
                "project": tree["project"],
                "worktree": key,
                "environment": "dev",
                "status": "success",
                "started": "2026-01-01",
            },
        )
        store.put(
            "artifact",
            key,
            {
                "run": key,
                "project": tree["project"],
                "worktree": key,
                "environment": "dev",
                "node": "export",
                "filename": "report.csv",
                "media_type": "text/csv",
                "storage_kind": "download",
                "size": 0,
                "signature": [],
            },
        )
        credentials.consent("admin", tree["project"], "https://example.com/repo.git")
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", capture)
    try:
        assert store.worktrees(first["project"]) == [first]
        assert store.find_worktree(first["project"], first["branch"]) == first
        assert store.find_worktree(first["project"], "missing") is None
        assert [c["id"] for c in projects.snapshot(first["id"])["conflicts"]] == [first["id"]]
        assert store.has_conflicts(first["id"])
        assert not store.has_conflicts("missing")
        assert [a["id"] for a in store.artifacts(project=first["project"])] == [first["id"]]
        assert [a["id"] for a in store.artifacts(worktree=second["id"])] == [second["id"]]
        credentials.forget_project(first["project"])
        assert not credentials.consented("admin", first["project"], "https://example.com/repo.git")
        assert credentials.consented("admin", second["project"], "https://example.com/repo.git")
    finally:
        event.remove(store.engine, "before_cursor_execute", capture)
    queries = [s for s in statements if s.startswith(("SELECT", "DELETE"))]
    assert queries and all("WHERE" in statement for statement in queries)


def test_oidc_transaction_count_and_clear_do_not_load_provider_snapshots(store, monkeypatch):
    for key in ("first", "second"):
        store.put(
            "oidc_transaction",
            key,
            {
                "browser": "browser",
                "nonce": "nonce",
                "verifier": "verifier",
                "revision": "revision",
                "metadata": {"arbitrary": True},
                "expires": 123.0,
            },
        )

    def refuse_record(*args):
        pytest.fail("Counting or deleting transactions must not deserialize their snapshots")

    monkeypatch.setattr(store, "_record", refuse_record)
    assert store.count_oidc_transactions() == 2
    store.delete_oidc_transactions()
    assert store.count_oidc_transactions() == 0


def test_visible_projects_come_with_their_role_from_one_query(store):
    auth = Auth(store)
    member = auth.create_user("member", "test-password-123")
    projects = Projects(store)
    created = [projects.create(f"Project {index}")["project"] for index in range(4)]
    for role, project in (("reader", created[2]), ("editor", created[1])):
        store.put("access", project, {"members": {member["id"]: role}, "connections": []})
    store.put("access", created[3], {"members": {"admin": "admin"}, "connections": []})
    admin = store.get("user", "admin")
    statements = []

    def record(connection, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", record)
    try:
        visible = store.visible_projects(member)
        assert len(statements) == 1
        everything = store.visible_projects(admin)
        assert len(statements) == 2
    finally:
        event.remove(store.engine, "before_cursor_execute", record)
    assert [(p["id"], p["role"]) for p in visible] == [(created[1], "editor"), (created[2], "reader")]
    assert [(p["id"], p["role"]) for p in everything] == [(project, "admin") for project in created]
    assert visible[0] == {**store.get("project", created[1]), "role": "editor"}
