"""Data Catalog: feeds_catalog environment, cached schemas, search, visibility, history, import/export and scale."""

import copy
import csv
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import duckdb
import pytest
from alembic import command
from fastapi.testclient import TestClient
from helpers import wait_run
from sqlalchemy.exc import IntegrityError

from duckpad.app import create_app
from duckpad.builtin_templates import BUILTINS
from duckpad.bundle import bundle_to_files
from duckpad.migrations import configuration, migration_connection
from duckpad.models import Environment
from duckpad.paths import InstancePaths
from duckpad.store import Store, metadata_engine

PASSWORD = "individual-test-password"

NATIVE_CONNECTOR = {
    "id": "native",
    "family": "database",
    "name": "DuckDB file",
    "parameters": [{"name": "database", "type": "file"}],
    "capabilities": ["read", "write"],
    "init_sql": "ATTACH {{ database }} AS {{ alias }};",
}


def make_warehouse(path, *, with_comments=True, extra_columns=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE SCHEMA sales")
        db.execute(
            "CREATE TABLE sales.orders ("
            "order_id VARCHAR, customer_id VARCHAR, order_date DATE, "
            "status VARCHAR, channel VARCHAR, amount DECIMAL(12,2), currency VARCHAR)"
        )
        db.execute(
            "INSERT INTO sales.orders VALUES ('O1', 'C1', DATE '2026-10-01', 'paid', 'Web', 100.50, 'EUR')"
        )
        db.execute("CREATE TABLE sales.customers (customer_id VARCHAR, customer_name VARCHAR)")
        db.execute("INSERT INTO sales.customers VALUES ('C1', 'Acme')")
        db.execute("CREATE VIEW sales.paid_orders AS SELECT order_id, amount FROM sales.orders")
        if extra_columns:
            ddl = ", ".join(f'"{name}" VARCHAR' for name in extra_columns)
            db.execute(f"CREATE TABLE sales.wide ({ddl})")
        if with_comments:
            db.execute("COMMENT ON TABLE sales.orders IS 'Order ledger of the web shop.'")
            db.execute("COMMENT ON COLUMN sales.orders.order_id IS 'Unique order identifier.'")
            db.execute("COMMENT ON COLUMN sales.orders.amount IS 'Gross amount without VAT (café résumé).'")
            db.execute("COMMENT ON VIEW sales.paid_orders IS 'Paid orders only.'")
    return path


def load_table_bundle(
    connection="warehouse", schema="sales", table="orders", label="Orders", documentation=None
):
    return {
        "flow": {
            "name": "Project",
            "nodes": [
                {
                    "id": "orders",
                    "label": label,
                    "template": "load_table",
                    "params": {"connection": connection, "schema": schema, "table": table},
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        },
        "templates": dict(BUILTINS),
        "components": {},
        "documentation": documentation or {},
    }


def load_csv_bundle(connection="storage", file="orders.csv", label="Orders CSV", documentation=None):
    return {
        "flow": {
            "name": "Files Project",
            "nodes": [
                {
                    "id": "orders_csv",
                    "label": label,
                    "template": "load_csv",
                    "params": {"connection": connection, "file": file},
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        },
        "templates": dict(BUILTINS),
        "components": {},
        "documentation": documentation or {},
    }


def make_storage_dir(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "orders.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["order_id", "amount", "currency"])
        writer.writerow(["O1", "120.50", "EUR"])
    nested = root / "archive" / "2026"
    nested.mkdir(parents=True, exist_ok=True)
    with (nested / "q4.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["region", "revenue"])
        writer.writerow(["North", "999"])
    return root


def login_headers(app, username, role="member"):
    user = app.state.auth.create_user(username, PASSWORD, role)
    token = app.state.auth.login(username, PASSWORD)
    return user, {"cookie": f"duckpad_session={token}"}


def create_project(client, services, name, bundle, connections=(), headers=None):
    res = client.post("/api/projects", json={"name": name}, headers=headers)
    assert res.status_code == 200, res.text
    wt = res.json()
    snap = services.projects.snapshot(wt["id"])
    bundle = copy.deepcopy(bundle)
    bundle["flow"]["name"] = name
    services.projects.write(wt["id"], snap["revision"], bundle_to_files(bundle))
    if connections:
        services.engine.access.grant_connections(wt["project"], list(connections))
    return wt


@pytest.fixture
def env(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
            ).status_code
            == 200
        )
        services = app.state.services
        db_dev = make_warehouse(tmp_path / "warehouses" / "dev" / "warehouse.duckdb", with_comments=False)
        db_prod = make_warehouse(tmp_path / "warehouses" / "prod" / "warehouse.duckdb", with_comments=True)
        storage_prod = make_storage_dir(tmp_path / "storage" / "prod")
        storage_dev = make_storage_dir(tmp_path / "storage" / "dev")
        services.catalog.save("connector", copy.deepcopy(NATIVE_CONNECTOR))
        services.catalog.save(
            "connection",
            {
                "id": "warehouse",
                "name": "Sales warehouse",
                "connector": "native",
                "environments": {
                    "dev": {"database": str(db_dev)},
                    "prod": {"database": str(db_prod)},
                },
            },
            create=True,
        )
        services.catalog.save(
            "connection",
            {
                "id": "storage",
                "name": "Sample storage",
                "connector": "folder",
                "environments": {
                    "dev": {"root": str(storage_dev)},
                    "prod": {"root": str(storage_prod)},
                },
            },
            create=True,
        )
        yield app, client, services, tmp_path, db_prod, storage_prod


def test_feeds_catalog_default_uniqueness_concurrency_and_delete(env):
    _app, client, services, _tmp, _db, _st = env
    envs = {e["id"]: e for e in services.catalog.environments()}
    assert envs["prod"]["feeds_catalog"] is True
    assert envs["dev"]["feeds_catalog"] is False

    # Enabling feeds_catalog on dev automatically clears it from prod.
    res = client.put(
        "/api/environments/dev",
        json={"label": "dev", "color": "#31a878", "confirm_before_run": False, "feeds_catalog": True},
    )
    assert res.status_code == 200
    envs = {e["id"]: e for e in res.json()["environment_details"]}
    assert envs["dev"]["feeds_catalog"] is True
    assert envs["prod"]["feeds_catalog"] is False

    # Updating an environment without specifying feeds_catalog preserves its current value.
    res = client.put(
        "/api/environments/dev",
        json={"label": "Development", "color": "#31a878", "confirm_before_run": False},
    )
    assert res.status_code == 200
    envs = {e["id"]: e for e in res.json()["environment_details"]}
    assert envs["dev"]["feeds_catalog"] is True

    # Creating a new environment with feeds_catalog=True transfers the flag cleanly.
    res = client.post(
        "/api/environments",
        json={
            "id": "staging",
            "label": "Staging",
            "color": "#2563eb",
            "confirm_before_run": False,
            "feeds_catalog": True,
        },
    )
    assert res.status_code == 200
    envs = {e["id"]: e for e in res.json()["environment_details"]}
    assert [eid for eid, item in envs.items() if item["feeds_catalog"]] == ["staging"]

    # Simultaneous updates from multiple threads must always leave strictly one environment enabled.
    def toggle(eid):
        services.catalog.save_environment(
            {"id": eid, "label": eid, "color": "#123456", "confirm_before_run": False, "feeds_catalog": True}
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(toggle, eid) for eid in ["dev", "prod", "staging"] * 4]
        for future in futures:
            future.result()
    active = [e["id"] for e in services.catalog.environments() if e["feeds_catalog"]]
    assert len(active) == 1

    # Database-level partial unique index prevents two rows from having feeds_catalog=1 directly.
    with pytest.raises(IntegrityError), services.store.transaction() as session:
        session.add(
            Environment(
                id="dup_env",
                label="Duplicate",
                color="#000000",
                confirm_before_run=False,
                feeds_catalog=True,
            )
        )

    # Deleting the environment carrying feeds_catalog leaves the catalog without one.
    winner = active[0]
    assert client.delete(f"/api/environments/{winner}").status_code == 200
    overview = client.get("/api/data-catalog").json()
    assert overview["environment"] is None
    assert overview["is_admin"] is True


def test_upgrade_without_prod_leaves_no_catalog_environment(tmp_path):
    """Upgrading an existing instance whose environments lack `prod` sets feeds_catalog on none."""
    home = tmp_path / "upgrade_no_prod"
    home.mkdir()
    db_path = InstancePaths(home).database
    engine = metadata_engine(db_path)
    try:
        with migration_connection(engine) as conn:
            command.upgrade(configuration(conn), "0004_shared_descriptions")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as raw, raw:
        raw.execute("DELETE FROM environment WHERE id = 'prod'")
    store = Store(home)
    try:
        envs = store.all("environment")
        assert [e["id"] for e in envs] == ["dev"]
        assert envs[0]["feeds_catalog"] is False
    finally:
        store.close()


def test_refresh_cache_unreachable_preserves_last_list_and_error(env):
    _app, client, _services, _tmp, db_prod, _st = env
    # Before refresh, no cached tables yet.
    overview = client.get("/api/data-catalog").json()
    assert overview["environment"]["id"] == "prod"
    wh = next(c for c in overview["connections"] if c["id"] == "warehouse")
    assert wh["refreshed_at"] is None
    assert wh["resources"] == []

    # On-demand refresh discovers tables, views, columns, types and comments in prod.
    res = client.post("/api/data-catalog/connections/warehouse/refresh")
    assert res.status_code == 200, res.text
    assert res.json()["table_count"] == 3
    first_refreshed_at = res.json()["refreshed_at"]
    assert first_refreshed_at

    overview = client.get("/api/data-catalog").json()
    wh = next(c for c in overview["connections"] if c["id"] == "warehouse")
    assert wh["refreshed_at"] == first_refreshed_at
    assert wh["last_error"] is None
    by_name = {r["name"]: r for r in wh["resources"]}
    assert set(by_name) == {"customers", "orders", "paid_orders"}
    assert by_name["paid_orders"]["is_view"] is True
    assert by_name["orders"]["total_columns"] == 7
    assert by_name["orders"]["described_columns"] == 2  # order_id & amount DB comments

    # Replace the DuckDB file with unreadable bytes so refreshing fails as unreachable.
    backup = db_prod.with_suffix(".duckdb.away")
    shutil.move(db_prod, backup)
    db_prod.write_bytes(b"not a valid duckdb database")
    try:
        # Viewing the catalog and table detail never queries the external database.
        detail = client.get(
            "/api/data-catalog/resource",
            params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
        )
        assert detail.status_code == 200
        body = detail.json()
        assert body["description"]["text"] == "Order ledger of the web shop."
        assert body["description"]["origin"] == "database"
        cols = {c["name"]: c for c in body["columns"]}
        assert cols["amount"]["type"] == "DECIMAL(12,2)"
        assert cols["amount"]["origin"] == "database"
        assert cols["currency"]["description"] == ""

        # Refreshing while unreachable fails, records last_error, and keeps the last cached list and date.
        failed = client.post("/api/data-catalog/connections/warehouse/refresh")
        assert failed.status_code == 422
        overview_after_fail = client.get("/api/data-catalog").json()
        wh_after = next(c for c in overview_after_fail["connections"] if c["id"] == "warehouse")
        assert wh_after["refreshed_at"] == first_refreshed_at
        assert wh_after["last_error"]
        assert wh_after["last_error_at"]
        assert {r["name"] for r in wh_after["resources"]} == {"customers", "orders", "paid_orders"}
    finally:
        db_prod.unlink(missing_ok=True)
        shutil.move(backup, db_prod)

    # Refreshing again once reachable clears last_error.
    ok = client.post("/api/data-catalog/connections/warehouse/refresh")
    assert ok.status_code == 200
    wh_recovered = next(
        c for c in client.get("/api/data-catalog").json()["connections"] if c["id"] == "warehouse"
    )
    assert wh_recovered["last_error"] is None


def test_storage_shows_known_files_and_browses_folder_by_folder(env):
    _app, client, services, _tmp, _db, _st = env
    # Storage connections refuse whole-connection refresh.
    assert client.post("/api/data-catalog/connections/storage/refresh").status_code == 422

    # Before any project reads or describes files, storage shows no files (never scans the whole root).
    st = next(c for c in client.get("/api/data-catalog").json()["connections"] if c["id"] == "storage")
    assert st["resources"] == []

    # A project reading orders.csv on main makes orders.csv appear in the catalog.
    wt = create_project(client, services, "Northstar", load_csv_bundle("storage", "orders.csv"), ["storage"])
    # Running in prod also caches orders.csv's columns automatically.
    wait_run(services.store, services.engine.launch(wt["id"], "prod"))

    st = next(c for c in client.get("/api/data-catalog").json()["connections"] if c["id"] == "storage")
    assert [r["name"] for r in st["resources"]] == ["orders.csv"]
    assert st["resources"][0]["total_columns"] == 3

    # Folder-by-folder browsing shows one level at a time.
    root_level = client.get("/api/data-catalog/connections/storage/files").json()
    names = {(e["kind"], e["name"], e["known"]) for e in root_level["entries"]}
    assert ("folder", "archive", False) in names
    assert ("file", "orders.csv", True) in names
    assert all(e["name"] != "q4.csv" for e in root_level["entries"])

    sub = client.get("/api/data-catalog/connections/storage/files", params={"path": "archive/2026"}).json()
    assert [e["full_path"] for e in sub["entries"]] == ["archive/2026/q4.csv"]

    # Path traversal is rejected.
    assert (
        client.get("/api/data-catalog/connections/storage/files", params={"path": "../dev"}).status_code
        == 422
    )

    # Inspecting a single file on demand caches its columns.
    inspected = client.post(
        "/api/data-catalog/connections/storage/files/inspect",
        json={"path": "archive/2026/q4.csv"},
    )
    assert inspected.status_code == 200
    assert [c["name"] for c in inspected.json()["columns"]] == ["region", "revenue"]

    st = next(c for c in client.get("/api/data-catalog").json()["connections"] if c["id"] == "storage")
    assert {r["name"] for r in st["resources"]} == {"orders.csv", "archive/2026/q4.csv"}


def test_visibility_read_by_overrides_and_permissions(env):
    app, client, services, _tmp, _db, _st = env
    assert client.post("/api/data-catalog/connections/warehouse/refresh").status_code == 200

    # Two projects read sales.orders on main; one overrides amount description.
    p_visible = create_project(
        client,
        services,
        "Customer margin",
        load_table_bundle(
            label="Orders",
            documentation={"columns": {"orders:result": {"amount": "Project-only net amount."}}},
        ),
        ["warehouse"],
    )
    create_project(
        client,
        services,
        "Secret finance",
        load_table_bundle(
            label="Secret orders",
            documentation={"columns": {"orders:result": {"currency": "Hidden override."}}},
        ),
        ["warehouse"],
    )

    reader, reader_headers = login_headers(app, "alice_reader")
    editor, editor_headers = login_headers(app, "bob_editor")
    _outsider, outsider_headers = login_headers(app, "charlie_outsider")
    app.state.access.member(p_visible["project"], reader["id"], "reader")
    app.state.access.member(p_visible["project"], editor["id"], "editor")

    # Outsider sees no connections and gets 404 on direct catalog calls.
    assert client.get("/api/data-catalog", headers=outsider_headers).json()["connections"] == []
    assert (
        client.get(
            "/api/data-catalog/resource",
            params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
            headers=outsider_headers,
        ).status_code
        == 404
    )

    # Reader sees only warehouse (not storage), sees Customer margin in Read by, and counts Secret finance.
    r_overview = client.get("/api/data-catalog", headers=reader_headers).json()
    assert [c["id"] for c in r_overview["connections"]] == ["warehouse"]
    assert r_overview["connections"][0]["can_edit"] is False

    r_detail = client.get(
        "/api/data-catalog/resource",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
        headers=reader_headers,
    ).json()
    assert [r["project_name"] for r in r_detail["read_by"]["readers"]] == ["Customer margin"]
    assert r_detail["read_by"]["hidden_project_count"] == 1
    assert [o["project_name"] for o in r_detail["overrides"]["items"]] == ["Customer margin"]
    assert r_detail["overrides"]["items"][0]["column"] == "amount"
    assert r_detail["overrides"]["hidden_project_count"] == 1
    assert "Secret finance" not in str(r_detail)
    assert "Hidden override" not in str(r_detail)

    # Reader cannot edit descriptions.
    denied = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [{"target": "column", "column": "currency", "description": "EUR"}],
        },
        headers=reader_headers,
    )
    assert denied.status_code == 403

    # Editor can edit when description_editors="editors", and cannot when switched to "admins".
    ok = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [{"target": "column", "column": "currency", "description": "ISO currency code."}],
        },
        headers=editor_headers,
    )
    assert ok.status_code == 200

    conn = services.store.get("connection", "warehouse")
    services.catalog.save("connection", {**conn, "description_editors": "admins"})
    admins_only = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [{"target": "column", "column": "currency", "description": "Blocked"}],
        },
        headers=editor_headers,
    )
    assert admins_only.status_code == 403
    assert admins_only.json()["detail"]["code"] == "shared_descriptions_admin_only"


def test_search_accent_case_insensitive_history_restore_and_import_export(env):
    _app, client, _services, _tmp, _db, _st = env
    assert client.post("/api/data-catalog/connections/warehouse/refresh").status_code == 200

    # Edit currency twice so history has multiple entries.
    for text in ("First currency note", "ISO 4217 currency code."):
        res = client.put(
            "/api/data-catalog/descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [{"target": "column", "column": "currency", "description": text}],
            },
        )
        assert res.status_code == 200

    hist = client.get(
        "/api/data-catalog/history",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    assert len(hist["entries"]) == 2
    assert hist["entries"][0]["description"] == "ISO 4217 currency code."
    assert hist["entries"][0]["previous_description"] == "First currency note"
    assert hist["entries"][0]["author_name"] == "admin"

    # Search ignores case and accents across table names, column names, and descriptions.
    res_accent = client.get("/api/data-catalog", params={"q": "CAFE RESUME"}).json()
    wh = next(c for c in res_accent["connections"] if c["id"] == "warehouse")
    assert [r["name"] for r in wh["resources"]] == ["orders"]
    assert "amount" in wh["resources"][0]["matched_columns"]

    res_combo = client.get("/api/data-catalog", params={"q": "orders iso 4217"}).json()
    wh = next(c for c in res_combo["connections"] if c["id"] == "warehouse")
    assert [r["name"] for r in wh["resources"]] == ["orders"]
    assert "currency" in wh["resources"][0]["matched_columns"]

    # Export single table and whole connection.
    tbl_exp = client.get(
        "/api/data-catalog/export",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    assert tbl_exp["scope"] == "resource"
    assert len(tbl_exp["rows"]) == 7

    conn_exp = client.get("/api/data-catalog/export", params={"connection": "warehouse"}).json()
    assert conn_exp["scope"] == "connection"
    assert len(conn_exp["rows"]) == 7 + 2 + 2  # orders + customers + paid_orders

    # Bulk import updates only provided rows and preserves absent rows.
    imp = client.post(
        "/api/data-catalog/import",
        json={
            "connection": "warehouse",
            "resources": [
                {
                    "kind": "table",
                    "schema": "sales",
                    "name": "orders",
                    "entries": [{"target": "column", "column": "status", "description": "Paid or refunded."}],
                },
                {
                    "kind": "table",
                    "schema": "sales",
                    "name": "customers",
                    "entries": [
                        {"target": "column", "column": "customer_name", "description": "Display name."}
                    ],
                },
            ],
        },
    )
    assert imp.status_code == 200
    assert imp.json()["changed_count"] == 2

    # Absent column `currency` kept its description untouched.
    detail = client.get(
        "/api/data-catalog/resource",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    cols = {c["name"]: c for c in detail["columns"]}
    assert cols["status"]["description"] == "Paid or refunded."
    assert cols["currency"]["description"] == "ISO 4217 currency code."


def test_scale_5000_tables_and_300_columns_stay_fast(env):
    _app, client, services, _tmp, _db, _st = env
    tables = [{"schema": f"s{i // 1000}", "name": f"tbl_{i:04d}", "view": False} for i in range(5000)]
    columns_by_table = {
        (t["schema"], t["name"]): [
            {"ordinal": 1, "name": "id", "type": "BIGINT"},
            {"ordinal": 2, "name": "label", "type": "VARCHAR"},
        ]
        for t in tables
    }
    wide_cols = [{"ordinal": idx, "name": f"col_{idx:03d}", "type": "VARCHAR"} for idx in range(1, 321)]
    columns_by_table.pop(("s0", "tbl_0000"))
    tables[0] = {"schema": "s0", "name": "wide_320", "view": False}
    columns_by_table[("s0", "wide_320")] = wide_cols
    services.store.save_catalog_database_schema(
        "warehouse", "prod", tables, columns_by_table, truncated=False
    )
    admin = services.store.find_user("admin")
    services.store.save_shared_descriptions(
        "warehouse",
        "table",
        "s0",
        "wide_320",
        [("column", "col_150", "Café résumé metric")],
        author_id=admin["id"],
        author_name=admin["username"],
    )

    t0 = time.monotonic()
    overview = client.get("/api/data-catalog").json()
    elapsed_overview = time.monotonic() - t0
    wh = next(c for c in overview["connections"] if c["id"] == "warehouse")
    assert len(wh["resources"]) == 5000
    assert elapsed_overview < 2.0

    t1 = time.monotonic()
    searched = client.get("/api/data-catalog", params={"q": "cafe resume"}).json()
    elapsed_search = time.monotonic() - t1
    wh_search = next(c for c in searched["connections"] if c["id"] == "warehouse")
    assert [r["name"] for r in wh_search["resources"]] == ["wide_320"]
    assert elapsed_search < 2.0

    t2 = time.monotonic()
    detail = client.get(
        "/api/data-catalog/resource",
        params={"connection": "warehouse", "kind": "table", "schema": "s0", "name": "wide_320"},
    ).json()
    elapsed_detail = time.monotonic() - t2
    assert len(detail["columns"]) == 320
    assert detail["described_count"] == 1
    assert elapsed_detail < 1.0


def test_multi_connection_project_search_invalidation_and_history_current(env):
    """A project reading both a database table and a storage file appears under both connections,
    search reflects newly committed project resources without matching overridden DB comments,
    and history returns authoritative current descriptions alongside entries.
    """
    _app, client, services, _tmp, _db, _st = env
    assert client.post("/api/data-catalog/connections/warehouse/refresh").status_code == 200

    # One project reads BOTH warehouse.sales.orders and storage/orders.csv on main.
    combined_bundle = {
        "flow": {
            "name": "Combined",
            "nodes": [
                {
                    "id": "orders",
                    "label": "Orders table",
                    "template": "load_table",
                    "params": {"connection": "warehouse", "schema": "sales", "table": "orders"},
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "orders_csv",
                    "label": "Orders file",
                    "template": "load_csv",
                    "params": {"connection": "storage", "file": "orders.csv"},
                    "position": {"x": 200, "y": 0},
                },
            ],
            "edges": [],
        },
        "templates": dict(BUILTINS),
        "components": {},
        "documentation": {
            "columns": {
                "orders:result": {"amount": "Warehouse override"},
                "orders_csv:result": {"amount": "Storage override"},
            }
        },
    }
    wt = create_project(client, services, "Combined", combined_bundle, ["warehouse", "storage"])

    # Warm the search index before committing another storage file to the project.
    initial_search = client.get("/api/data-catalog", params={"q": "orders.csv"}).json()
    st_initial = next(c for c in initial_search["connections"] if c["id"] == "storage")
    assert [r["name"] for r in st_initial["resources"]] == ["orders.csv"]

    # Both connections report Combined as a reader and surface its overrides.
    wh_detail = client.get(
        "/api/data-catalog/resource",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    st_detail = client.get(
        "/api/data-catalog/resource",
        params={"connection": "storage", "kind": "file", "schema": "", "name": "orders.csv"},
    ).json()
    assert [r["project_name"] for r in wh_detail["read_by"]["readers"]] == ["Combined"]
    assert [o["project_description"] for o in wh_detail["overrides"]["items"]] == ["Warehouse override"]
    assert [r["project_name"] for r in st_detail["read_by"]["readers"]] == ["Combined"]
    assert [o["project_description"] for o in st_detail["overrides"]["items"]] == ["Storage override"]

    # Commit a new storage file node on main; search immediately discovers it.
    snap = services.projects.snapshot(wt["id"])
    updated = copy.deepcopy(combined_bundle)
    updated["flow"]["nodes"].append(
        {
            "id": "q4_csv",
            "label": "Q4 file",
            "template": "load_csv",
            "params": {"connection": "storage", "file": "archive/2026/q4.csv"},
            "position": {"x": 400, "y": 0},
        }
    )
    services.projects.write(wt["id"], snap["revision"], bundle_to_files(updated))
    after_commit = client.get("/api/data-catalog", params={"q": "q4.csv"}).json()
    st_after = next(c for c in after_commit["connections"] if c["id"] == "storage")
    assert [r["name"] for r in st_after["resources"]] == ["archive/2026/q4.csv"]

    # Replacing a DB comment with a shared description stops search matching the replaced DB text.
    assert (
        client.put(
            "/api/data-catalog/descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [{"target": "column", "column": "amount", "description": "Net order total."}],
            },
        ).status_code
        == 200
    )
    stale_search = client.get("/api/data-catalog", params={"q": "cafe resume"}).json()
    wh_stale = next(c for c in stale_search["connections"] if c["id"] == "warehouse")
    assert wh_stale["resources"] == []

    # History returns current shared descriptions alongside audit entries.
    hist = client.get(
        "/api/data-catalog/history",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    assert hist["current"]["columns"]["amount"] == "Net order total."

    # Refreshing when bulk column metadata is unavailable preserves previously cached columns.
    services.store.save_catalog_database_schema(
        "warehouse",
        "prod",
        [{"schema": "sales", "name": "orders", "view": False}],
        None,
        truncated=False,
    )
    preserved = client.get(
        "/api/data-catalog/resource",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    assert len(preserved["columns"]) == 7


def test_save_descriptions_rejects_stale_expected_value(env):
    _app, client, _services, _tmp, _db, _st = env
    assert client.post("/api/data-catalog/connections/warehouse/refresh").status_code == 200

    # Save an initial shared description from an empty expected state.
    initial = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {
                    "target": "column",
                    "column": "currency",
                    "description": "ISO currency code.",
                    "expected": "",
                }
            ],
        },
    )
    assert initial.status_code == 200

    # Another edit updates the description while a stale draft still expects the empty value.
    stale = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {
                    "target": "column",
                    "column": "currency",
                    "description": "My competing draft.",
                    "expected": "",
                }
            ],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "description_changed"
    assert stale.json()["detail"]["current"] == "ISO currency code."
    assert stale.json()["detail"]["author"] == "admin"

    # The existing description and its history are untouched after a refused stale write.
    hist_after_conflict = client.get(
        "/api/data-catalog/history",
        params={"connection": "warehouse", "kind": "table", "schema": "sales", "name": "orders"},
    ).json()
    assert hist_after_conflict["current"]["columns"]["currency"] == "ISO currency code."
    assert len(hist_after_conflict["entries"]) == 1

    # Saving the exact same text with a stale expected value does not conflict or duplicate history.
    identical = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {
                    "target": "column",
                    "column": "currency",
                    "description": "ISO currency code.",
                    "expected": "",
                }
            ],
        },
    )
    assert identical.status_code == 200
    assert identical.json()["changed"] is False

    # Confirming with the latest current text succeeds.
    confirmed = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {
                    "target": "column",
                    "column": "currency",
                    "description": "My competing draft.",
                    "expected": "ISO currency code.",
                }
            ],
        },
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["changed"] is True

    # Clearing the description concurrently also causes a stale save to conflict with current="".
    cleared = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [{"target": "column", "column": "currency", "description": ""}],
        },
    )
    assert cleared.status_code == 200
    stale_after_clear = client.put(
        "/api/data-catalog/descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {
                    "target": "column",
                    "column": "currency",
                    "description": "Updated after clear.",
                    "expected": "My competing draft.",
                }
            ],
        },
    )
    assert stale_after_clear.status_code == 409
    assert stale_after_clear.json()["detail"]["code"] == "description_changed"
    assert stale_after_clear.json()["detail"]["current"] == ""
