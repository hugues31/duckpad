"""Shared source descriptions, database comments, SQL source resolution, permissions and performance."""

import copy
import time

import duckdb
import pytest
from fastapi.testclient import TestClient
from helpers import wait_run

from duckpad import connection_probe
from duckpad.app import create_app
from duckpad.builtin_templates import BUILTINS
from duckpad.bundle import bundle_to_files

PASSWORD = "individual-test-password"

NATIVE_CONNECTOR = {
    "id": "native",
    "family": "database",
    "name": "Attached DuckDB",
    "parameters": [{"name": "database", "type": "file"}],
    "capabilities": ["read", "write"],
    "init_sql": "ATTACH {{ database }} AS {{ alias }};",
}


def make_duckdb_warehouse(tmp_path, *, columns=None, with_comments=True):
    """Create a DuckDB file with sales.orders, sales.customers and a view, optionally commented."""
    db_dir = tmp_path / "warehouses" / "dev"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "warehouse.duckdb"
    with duckdb.connect(str(db_path)) as db:
        db.execute("CREATE SCHEMA sales")
        if columns is None:
            db.execute(
                "CREATE TABLE sales.orders ("
                "order_id VARCHAR, customer_id VARCHAR, status VARCHAR, amount DECIMAL(12,2), currency VARCHAR)"
            )
            db.execute("INSERT INTO sales.orders VALUES ('O1', 'C1', 'paid', 100.00, 'EUR')")
            db.execute("CREATE TABLE sales.customers (customer_id VARCHAR, name VARCHAR)")
            db.execute("INSERT INTO sales.customers VALUES ('C1', 'Acme')")
            db.execute("CREATE VIEW sales.paid_orders_view AS SELECT order_id, amount FROM sales.orders")
            if with_comments:
                db.execute("COMMENT ON TABLE sales.orders IS 'DB orders table comment.'")
                db.execute("COMMENT ON COLUMN sales.orders.order_id IS 'DB order_id comment.'")
                db.execute("COMMENT ON COLUMN sales.orders.amount IS 'DB amount comment.'")
                db.execute("COMMENT ON VIEW sales.paid_orders_view IS 'DB paid view comment.'")
        else:
            ddl = ", ".join(f'"{name}" VARCHAR' for name in columns)
            db.execute(f"CREATE TABLE sales.wide ({ddl})")
            placeholders = ", ".join(["'x'"] * len(columns))
            db.execute(f"INSERT INTO sales.wide VALUES ({placeholders})")
            if with_comments:
                db.execute("COMMENT ON TABLE sales.wide IS 'Wide table with many columns.'")
                for name in columns[:50]:
                    db.execute(f"COMMENT ON COLUMN sales.wide.\"{name}\" IS 'DB comment for {name}'")
    return db_path


def load_table_bundle(connection="warehouse", schema="sales", table="orders", *, downstream=False):
    nodes = [
        {
            "id": "orders",
            "label": "Orders",
            "template": "load_table",
            "params": {"connection": connection, "schema": schema, "table": table},
            "position": {"x": 0, "y": 0},
        }
    ]
    edges = []
    templates = dict(BUILTINS)
    if downstream:
        nodes.append(
            {
                "id": "margin",
                "label": "Order margin",
                "template": "margin_calc",
                "params": {},
                "position": {"x": 240, "y": 0},
            }
        )
        edges.append(
            {
                "id": "e1",
                "source": "orders",
                "source_handle": "result",
                "target": "margin",
                "target_handle": "source",
            }
        )
        templates["margin_calc"] = (
            "-- @input source\n-- @output result\n"
            "SELECT order_id, amount AS gross_eur, amount * 1.2 AS with_vat FROM {{ source }};"
        )
    return {
        "flow": {"name": "Orders flow", "nodes": nodes, "edges": edges},
        "templates": templates,
        "components": {},
        "documentation": {},
    }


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
        db_path = make_duckdb_warehouse(tmp_path)
        services.catalog.save("connector", copy.deepcopy(NATIVE_CONNECTOR))
        services.catalog.save(
            "connection",
            {
                "id": "warehouse",
                "name": "Sales warehouse",
                "connector": "native",
                "environments": {"dev": {"database": str(db_path)}, "prod": {"database": str(db_path)}},
            },
            create=True,
        )
        yield app, client, services, db_path


def auth_headers(app, username, role="member"):
    user = app.state.auth.create_user(username, PASSWORD, role)
    token = app.state.auth.login(username, PASSWORD, peer=username)
    return user, {"authorization": "Bearer " + token, "cookie": ""}


def create_project(services, name, bundle, *, connections=("warehouse",), members=None):
    tree = services.projects.create(name, bundle)
    project_id = tree["project"]
    admin = services.store.find_user("admin")
    services.engine.access.own(tree, admin, list(connections))
    for user_id, role in (members or {}).items():
        services.engine.access.member(project_id, user_id, role)
    return tree


def test_shared_description_propagates_across_projects_without_run_or_commit(env):
    app, client, services, _ = env
    alice, alice_headers = auth_headers(app, "alice")
    bob, _ = auth_headers(app, "bob")

    proj_a = create_project(services, "Customer margin", load_table_bundle(), members={alice["id"]: "editor"})
    proj_b = create_project(
        services, "Returns analysis", load_table_bundle(), members={alice["id"]: "reader"}
    )
    # A third project reading the same table that Alice cannot open.
    create_project(services, "Secret executive", load_table_bundle(), members={bob["id"]: "admin"})

    commit_before = services.projects.snapshot(proj_a["id"])["commit"]
    resp = client.put(
        f"/api/worktrees/{proj_a['id']}/shared-descriptions",
        headers=alice_headers,
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {"target": "resource", "column": "", "description": "Shared order ledger."},
                {"target": "column", "column": "status", "description": "Payment status."},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True
    # No Git commit and no run were needed in Project A or Project B.
    assert services.projects.snapshot(proj_a["id"])["commit"] == commit_before
    assert services.store.all("run") == []

    # Project B sees both shared descriptions immediately without run or commit.
    resolved_b = client.get(
        f"/api/worktrees/{proj_b['id']}/documentation/resolved?environment=dev",
        headers=alice_headers,
    )
    assert resolved_b.status_code == 200, resolved_b.text
    out_b = resolved_b.json()["outputs"]["orders:result"]
    assert out_b["dataset"]["description"] == "Shared order ledger."
    assert out_b["dataset"]["origin"] == "shared"
    assert out_b["columns"]["status"]["description"] == "Payment status."
    assert out_b["columns"]["status"]["origin"] == "shared"
    assert out_b["resource"]["connection_name"] == "Sales warehouse"
    assert out_b["resource"]["project_count"] == 3
    # Alice sees Customer margin by name, and the third project only as a hidden count.
    assert [p["name"] for p in out_b["resource"]["other_projects"]] == ["Customer margin"]
    assert out_b["resource"]["hidden_other_projects"] == 1
    assert "Secret executive" not in resolved_b.text


def test_resolution_order_fallbacks_history_and_downstream_inheritance(env):
    _app, client, services, db_path = env
    tree = create_project(services, "Margin", load_table_bundle(downstream=True))

    # 1. Run the source node to populate cached database comments.
    run = wait_run(services.store, services.engine.launch(tree["id"], "dev"), timeout=30)
    assert run["status"] == "success", run

    # Delete the DuckDB file on disk to prove reading resolved pages NEVER touches the database.
    db_path.unlink()

    def resolved():
        r = client.get(f"/api/worktrees/{tree['id']}/documentation/resolved?environment=dev")
        assert r.status_code == 200, r.text
        return r.json()

    # Tier 3: Database comments show up for table and columns, and propagate downstream.
    data = resolved()
    out = data["outputs"]["orders:result"]
    assert out["dataset"]["description"] == "DB orders table comment."
    assert out["dataset"]["origin"] == "database"
    assert out["columns"]["order_id"]["description"] == "DB order_id comment."
    assert out["columns"]["order_id"]["origin"] == "database"
    assert out["columns"]["amount"]["description"] == "DB amount comment."
    assert out["columns"]["amount"]["origin"] == "database"
    assert data["inherited"]["margin:result"]["order_id"]["description"] == "DB order_id comment."
    assert data["inherited"]["margin:result"]["gross_eur"]["description"] == "DB amount comment."
    assert "with_vat" not in data["inherited"]["margin:result"]

    # Tier 2: Shared descriptions override database comments and record history.
    assert (
        client.put(
            f"/api/worktrees/{tree['id']}/shared-descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [
                    {"target": "resource", "column": "", "description": "Shared orders table."},
                    {"target": "column", "column": "amount", "description": "Shared amount in EUR."},
                ],
            },
        ).status_code
        == 200
    )
    data = resolved()
    out = data["outputs"]["orders:result"]
    assert out["dataset"]["description"] == "Shared orders table."
    assert out["dataset"]["origin"] == "shared"
    assert out["dataset"]["database_comment"] == "DB orders table comment."
    assert out["columns"]["amount"]["description"] == "Shared amount in EUR."
    assert out["columns"]["amount"]["origin"] == "shared"
    assert out["columns"]["amount"]["database_comment"] == "DB amount comment."
    assert data["inherited"]["margin:result"]["gross_eur"]["description"] == "Shared amount in EUR."

    # Tier 1: Project text overrides shared descriptions.
    snap = services.projects.snapshot(tree["id"])
    bundle = copy.deepcopy(snap["bundle"])
    bundle["documentation"] = {
        "datasets": {"orders:result": "Project orders note."},
        "columns": {"orders:result": {"amount": "Project gross amount."}},
    }
    services.projects.write(tree["id"], snap["revision"], bundle_to_files(bundle))

    data = resolved()
    out = data["outputs"]["orders:result"]
    assert out["dataset"]["description"] == "Project orders note."
    assert out["dataset"]["origin"] == "project"
    assert out["dataset"]["shared_description"] == "Shared orders table."
    assert out["columns"]["amount"]["description"] == "Project gross amount."
    assert out["columns"]["amount"]["origin"] == "project"
    assert out["columns"]["amount"]["shared_description"] == "Shared amount in EUR."
    assert data["inherited"]["margin:result"]["gross_eur"]["description"] == "Project gross amount."

    # Revert project override ("Use the shared one") -> returns to shared description.
    snap = services.projects.snapshot(tree["id"])
    bundle = copy.deepcopy(snap["bundle"])
    bundle["documentation"] = {"datasets": {}, "columns": {}}
    services.projects.write(tree["id"], snap["revision"], bundle_to_files(bundle))

    data = resolved()
    assert data["outputs"]["orders:result"]["dataset"]["origin"] == "shared"
    assert data["outputs"]["orders:result"]["columns"]["amount"]["origin"] == "shared"

    # Clear shared description -> falls back to database comment, and history records every step.
    assert (
        client.put(
            f"/api/worktrees/{tree['id']}/shared-descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [
                    {"target": "resource", "column": "", "description": ""},
                    {"target": "column", "column": "amount", "description": ""},
                ],
            },
        ).status_code
        == 200
    )
    data = resolved()
    assert data["outputs"]["orders:result"]["dataset"]["description"] == "DB orders table comment."
    assert data["outputs"]["orders:result"]["dataset"]["origin"] == "database"
    assert data["outputs"]["orders:result"]["columns"]["amount"]["description"] == "DB amount comment."
    assert data["outputs"]["orders:result"]["columns"]["amount"]["origin"] == "database"

    history = services.store.shared_description_history("warehouse")
    amount_history = [h for h in history if h["column_name"] == "amount"]
    assert len(amount_history) == 2
    assert amount_history[0]["previous_description"] == "Shared amount in EUR."
    assert amount_history[0]["description"] == ""
    assert amount_history[0]["author_name"] == "admin"
    assert amount_history[1]["previous_description"] == ""
    assert amount_history[1]["description"] == "Shared amount in EUR."


def test_explorer_and_preview_capture_database_comments(env):
    _, client, services, _ = env
    tree = create_project(services, "Explorer", load_table_bundle())

    # Explorer listing captures table, view, and column comments.
    listed = client.get(f"/api/worktrees/{tree['id']}/connections/warehouse/objects?environment=dev")
    assert listed.status_code == 200, listed.text
    comments = services.store.database_comments_for_connections(["warehouse"], "dev")
    by_key = {
        (c["schema_name"], c["table_name"], c["target_kind"], c["column_name"]): c["comment"]
        for c in comments
    }
    assert by_key[("sales", "orders", "resource", "")] == "DB orders table comment."
    assert by_key[("sales", "orders", "column", "order_id")] == "DB order_id comment."
    assert by_key[("sales", "paid_orders_view", "resource", "")] == "DB paid view comment."

    # Clear cached comments and verify table preview refreshes them for that table.
    services.store.replace_database_comments("warehouse", "dev", {})
    assert services.store.database_comments_for_connections(["warehouse"], "dev") == []
    preview = client.get(
        f"/api/worktrees/{tree['id']}/connections/warehouse/preview?environment=dev&schema=sales&table=orders"
    )
    assert preview.status_code == 200, preview.text
    refreshed = services.store.database_comments_for_connections(["warehouse"], "dev")
    assert any(c["column_name"] == "order_id" and c["comment"] == "DB order_id comment." for c in refreshed)


def test_storage_files_uploaded_files_and_sql_source_nodes(env, tmp_path):
    _, client, services, _ = env
    dev_root = tmp_path / "share_dev"
    prod_root = tmp_path / "share_prod"
    for root in (dev_root, prod_root):
        (root / "inbox").mkdir(parents=True)
        (root / "inbox" / "orders.csv").write_text("order_id,amount\nO1,10\n")
    services.catalog.save(
        "connection",
        {
            "id": "share",
            "name": "Finance share",
            "connector": "folder",
            "environments": {"dev": {"root": str(dev_root)}, "prod": {"root": str(prod_root)}},
        },
        create=True,
    )

    # Project 1 reads inbox/orders.csv via relative path, Project 2 via variable + absolute path.
    file_bundle_a = {
        "flow": {
            "name": "File A",
            "nodes": [
                {
                    "id": "src",
                    "template": "load_csv",
                    "params": {"connection": "share", "file": "inbox/orders.csv"},
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "upload",
                    "template": "load_csv",
                    "params": {"connection": "", "file": "local.csv"},
                    "position": {"x": 0, "y": 100},
                },
            ],
            "edges": [],
        },
        "templates": dict(BUILTINS),
        "components": {},
        "documentation": {},
    }
    file_bundle_b = {
        "flow": {
            "name": "File B",
            "nodes": [
                {
                    "id": "src",
                    "template": "load_csv",
                    "params": {"connection": "share", "file": "{{ var.dir }}/orders.csv"},
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        },
        "templates": dict(BUILTINS),
        "components": {},
        "documentation": {},
        "variables": {"dir": {"type": "text", "default": "./inbox", "environments": {}}},
    }
    proj_a = create_project(services, "File A", file_bundle_a, connections=("share",))
    proj_b = create_project(services, "File B", file_bundle_b, connections=("share",))

    assert (
        client.put(
            f"/api/worktrees/{proj_a['id']}/shared-descriptions",
            json={
                "connection": "share",
                "kind": "file",
                "schema": "",
                "name": "inbox/orders.csv",
                "entries": [{"target": "column", "column": "amount", "description": "CSV order total."}],
            },
        ).status_code
        == 200
    )

    res_a = client.get(f"/api/worktrees/{proj_a['id']}/documentation/resolved?environment=dev").json()
    # Uploaded file has no connection -> no shared binding.
    assert "upload:result" not in res_a["outputs"]
    assert res_a["outputs"]["src:result"]["resource"]["kind"] == "file"
    assert res_a["outputs"]["src:result"]["resource"]["name"] == "inbox/orders.csv"

    res_b = client.get(f"/api/worktrees/{proj_b['id']}/documentation/resolved?environment=dev").json()
    assert res_b["outputs"]["src:result"]["columns"]["amount"]["description"] == "CSV order total."
    assert res_b["outputs"]["src:result"]["columns"]["amount"]["origin"] == "shared"

    # Custom SQL source nodes: single resource passthrough vs computed vs multi-table join.
    sql_bundle = {
        "flow": {
            "name": "SQL sources",
            "nodes": [
                {
                    "id": "single",
                    "params": {"wh": "warehouse"},
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "joined",
                    "params": {"wh": "warehouse"},
                    "position": {"x": 0, "y": 120},
                },
            ],
            "edges": [],
        },
        "templates": {},
        "node_sql": {
            "nodes/single.sql": (
                '-- @param wh: connection = ""\n-- @output result\n'
                "WITH paid AS (SELECT order_id, amount, status FROM {{ wh }}.sales.orders WHERE status = 'paid')\n"
                "SELECT order_id, amount AS gross_eur, amount * 1.2 AS with_vat FROM paid;\n"
            ),
            "nodes/joined.sql": (
                '-- @param wh: connection = ""\n-- @output result\n'
                "SELECT o.order_id, c.name FROM {{ wh }}.sales.orders o "
                "JOIN {{ wh }}.sales.customers c ON o.customer_id = c.customer_id;\n"
            ),
        },
        "components": {},
        "documentation": {},
    }
    sql_proj = create_project(services, "SQL sources", sql_bundle, connections=("warehouse",))
    # Capture DB comments via a run on single.
    run = wait_run(services.store, services.engine.launch(sql_proj["id"], "dev"), timeout=30)
    assert run["status"] == "success", run

    res_sql = client.get(f"/api/worktrees/{sql_proj['id']}/documentation/resolved?environment=dev").json()
    assert "joined:result" not in res_sql["outputs"]
    single = res_sql["outputs"]["single:result"]
    assert single["all_passthrough"] is False
    assert single["passthrough_columns"] == {"order_id": "order_id", "gross_eur": "amount"}
    assert "with_vat" not in single["passthrough_columns"]
    assert single["columns"]["order_id"]["description"] == "DB order_id comment."
    assert single["columns"]["gross_eur"]["description"] == "DB amount comment."
    assert single["columns"]["gross_eur"]["source_column"] == "amount"


def test_mcp_assistant_and_lineage_expose_resolved_descriptions(env):
    app, client, services, _ = env
    tree = create_project(services, "Analytics", load_table_bundle(downstream=True))
    run = wait_run(services.store, services.engine.launch(tree["id"], "dev"), timeout=30)
    assert run["status"] == "success", run

    assert (
        client.put(
            f"/api/worktrees/{tree['id']}/shared-descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [
                    {"target": "resource", "column": "", "description": "Shared orders dataset."},
                    {"target": "column", "column": "status", "description": "Shared status text."},
                ],
            },
        ).status_code
        == 200
    )

    admin = services.store.find_user("admin")
    token = app.state.auth.create_api_token(admin, admin["id"], "MCP", scope="agent")["token"]
    headers = {"authorization": "Bearer " + token, "cookie": ""}

    def tool(name, **arguments):
        resp = client.post(
            f"/api/agent/tools/{name}",
            headers=headers,
            json={"worktree": tree["id"], "environment": "dev", **arguments},
        )
        assert resp.status_code == 200 and resp.json()["ok"], resp.text
        return resp.json()["result"]

    datasets = {item["id"]: item for item in tool("read_documentation", section="datasets")["items"]}
    assert datasets["orders:result"]["description"] == "Shared orders dataset."
    assert datasets["orders:result"]["source"] == "shared"

    effective = {
        (item["node"], item["column"]): item
        for item in tool("read_documentation", section="effective_columns")["items"]
    }
    assert effective[("orders", "order_id")]["description"] == "DB order_id comment."
    assert effective[("orders", "order_id")]["source"] == "database"
    assert effective[("orders", "status")]["description"] == "Shared status text."
    assert effective[("orders", "status")]["source"] == "shared"
    assert effective[("orders", "status")]["dataset_description"] == "Shared orders dataset."
    assert effective[("margin", "gross_eur")]["description"] == "DB amount comment."
    assert effective[("margin", "gross_eur")]["inherited_from"] == {
        "node": "orders",
        "port": "result",
        "column": "amount",
    }

    (orders_schema,) = tool("read_schemas", node="orders")["items"]
    assert orders_schema["description"] == "Shared orders dataset."
    assert orders_schema["description_source"] == "shared"
    cols = {c["name"]: c for c in orders_schema["columns"]}
    assert cols["order_id"]["description"] == "DB order_id comment."
    assert cols["order_id"]["description_source"] == "database"
    assert cols["status"]["description"] == "Shared status text."
    assert cols["status"]["description_source"] == "shared"

    # Column lineage exposes resolved descriptions on source steps.
    lineage = client.get(
        f"/api/worktrees/{tree['id']}/lineage/columns?node=margin&port=result&column=gross_eur&environment=dev"
    ).json()
    source_step = next(s for s in lineage["steps"] if s["node"] == "orders")
    assert source_step["description"] == "DB amount comment."


def test_access_control_and_connection_edit_policy(env):
    app, client, services, _ = env
    reader, reader_h = auth_headers(app, "reader_u")
    editor, editor_h = auth_headers(app, "editor_u")
    outsider, outsider_h = auth_headers(app, "outsider_u")

    granted_proj = create_project(
        services,
        "Granted",
        load_table_bundle(),
        connections=("warehouse",),
        members={reader["id"]: "reader", editor["id"]: "editor"},
    )
    ungranted_proj = create_project(
        services,
        "Ungranted",
        load_table_bundle(),
        connections=(),
        members={outsider["id"]: "editor"},
    )

    payload = {
        "connection": "warehouse",
        "kind": "table",
        "schema": "sales",
        "name": "orders",
        "entries": [{"target": "column", "column": "status", "description": "Order state."}],
    }
    # Editor in granted project succeeds by default (description_editors == "editors").
    assert (
        client.put(
            f"/api/worktrees/{granted_proj['id']}/shared-descriptions", headers=editor_h, json=payload
        ).status_code
        == 200
    )

    # Reader can read shared descriptions but cannot modify them.
    res_reader = client.get(
        f"/api/worktrees/{granted_proj['id']}/documentation/resolved?environment=dev", headers=reader_h
    )
    assert res_reader.status_code == 200
    assert res_reader.json()["outputs"]["orders:result"]["columns"]["status"]["description"] == "Order state."
    assert (
        client.put(
            f"/api/worktrees/{granted_proj['id']}/shared-descriptions", headers=reader_h, json=payload
        ).status_code
        == 403
    )

    # Account without access to the connection neither reads nor modifies its shared descriptions.
    res_ungranted = client.get(
        f"/api/worktrees/{ungranted_proj['id']}/documentation/resolved?environment=dev", headers=outsider_h
    )
    assert res_ungranted.status_code == 200
    assert res_ungranted.json()["outputs"] == {}
    assert (
        client.put(
            f"/api/worktrees/{ungranted_proj['id']}/shared-descriptions", headers=outsider_h, json=payload
        ).status_code
        == 403
    )

    # Restrict connection to instance admins only.
    conn = services.store.get("connection", "warehouse")
    services.catalog.save("connection", {**conn, "description_editors": "admins"})

    res_editor = client.get(
        f"/api/worktrees/{granted_proj['id']}/documentation/resolved?environment=dev", headers=editor_h
    ).json()
    assert res_editor["outputs"]["orders:result"]["resource"]["can_edit_shared"] is False
    assert res_editor["outputs"]["orders:result"]["resource"]["edit_reason"] == "admins_only"

    refused = client.put(
        f"/api/worktrees/{granted_proj['id']}/shared-descriptions", headers=editor_h, json=payload
    )
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "shared_descriptions_admin_only"

    # Instance admin can still edit.
    assert (
        client.put(
            f"/api/worktrees/{granted_proj['id']}/shared-descriptions",
            json={
                **payload,
                "entries": [{"target": "column", "column": "status", "description": "Admin updated."}],
            },
        ).status_code
        == 200
    )


def test_deleting_connection_cascades_shared_descriptions_history_and_comments(env):
    _, client, services, _ = env
    tree = create_project(services, "Delete check", load_table_bundle())
    client.get(f"/api/worktrees/{tree['id']}/connections/warehouse/objects?environment=dev")
    client.put(
        f"/api/worktrees/{tree['id']}/shared-descriptions",
        json={
            "connection": "warehouse",
            "kind": "table",
            "schema": "sales",
            "name": "orders",
            "entries": [
                {"target": "resource", "column": "", "description": "Orders ledger."},
                {"target": "column", "column": "status", "description": "Status."},
            ],
        },
    )
    catalog_resp = client.get("/api/catalog").json()
    assert catalog_resp["shared_description_counts"]["warehouse"] == 2
    assert len(services.store.shared_description_history("warehouse")) == 2
    assert len(services.store.database_comments_for_connections(["warehouse"], "dev")) > 0

    deleted = client.delete("/api/catalog/connection/warehouse")
    assert deleted.status_code == 200, deleted.text
    assert services.store.shared_descriptions_for_connections(["warehouse"]) == []
    assert services.store.shared_description_history("warehouse") == []
    assert services.store.database_comments_for_connections(["warehouse"], "dev") == []


def test_missing_or_unsupported_database_comments_never_error(env, monkeypatch):
    _, client, services, _ = env
    tree = create_project(services, "No comments", load_table_bundle())

    monkeypatch.setattr(connection_probe, "table_comments", lambda *a, **kw: None)
    monkeypatch.setattr(connection_probe, "all_comments", lambda *a, **kw: None)

    run = wait_run(services.store, services.engine.launch(tree["id"], "dev"), timeout=30)
    assert run["status"] == "success", run
    resolved = client.get(f"/api/worktrees/{tree['id']}/documentation/resolved?environment=dev")
    assert resolved.status_code == 200
    assert resolved.json()["outputs"]["orders:result"]["columns"] == {}


def test_wide_table_350_columns_resolves_smoothly(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
            ).status_code
            == 200
        )
        services = app.state.services
        col_names = [f"col_{i:03d}" for i in range(350)]
        db_path = make_duckdb_warehouse(tmp_path, columns=col_names, with_comments=True)
        services.catalog.save("connector", copy.deepcopy(NATIVE_CONNECTOR))
        services.catalog.save(
            "connection",
            {
                "id": "wide_wh",
                "name": "Wide warehouse",
                "connector": "native",
                "environments": {"dev": {"database": str(db_path)}},
            },
            create=True,
        )
        tree = create_project(
            services, "Wide project", load_table_bundle("wide_wh", "sales", "wide"), connections=("wide_wh",)
        )
        run = wait_run(services.store, services.engine.launch(tree["id"], "dev"), timeout=60)
        assert run["status"] == "success", run

        # Save 100 shared descriptions in one batch.
        resp = client.put(
            f"/api/worktrees/{tree['id']}/shared-descriptions",
            json={
                "connection": "wide_wh",
                "kind": "table",
                "schema": "sales",
                "name": "wide",
                "entries": [
                    {"target": "column", "column": name, "description": f"Shared {name}"}
                    for name in col_names[25:125]
                ],
            },
        )
        assert resp.status_code == 200, resp.text

        start = time.monotonic()
        resolved = client.get(f"/api/worktrees/{tree['id']}/documentation/resolved?environment=dev")
        elapsed = time.monotonic() - start
        assert resolved.status_code == 200
        cols = resolved.json()["outputs"]["orders:result"]["columns"]
        assert cols["col_000"]["origin"] == "database"
        assert cols["col_030"]["origin"] == "shared"
        assert len(cols) == 125
        assert elapsed < 2.0, f"Resolving 350-column table took {elapsed:.2f}s"


def test_column_target_requires_non_empty_column_name(env):
    _, client, services, _ = env
    tree = create_project(services, "Validation", load_table_bundle())

    for bad_name in ("", "   "):
        resp = client.put(
            f"/api/worktrees/{tree['id']}/shared-descriptions",
            json={
                "connection": "warehouse",
                "kind": "table",
                "schema": "sales",
                "name": "orders",
                "entries": [{"target": "column", "column": bad_name, "description": "Invalid."}],
            },
        )
        assert resp.status_code == 422, resp.text
    assert services.store.shared_descriptions_for_connections(["warehouse"]) == []


def test_partial_catalog_comment_failure_keeps_supported_comments(tmp_path):
    db_path = make_duckdb_warehouse(tmp_path)

    class ViewsUnsupportedCursor:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=None):
            if "duckdb_views()" in sql:
                raise duckdb.Error("views catalog not supported by driver")
            return self._inner.execute(sql, params)

    class AllUnsupportedCursor:
        def execute(self, _sql, _params=None):
            raise duckdb.Error("catalog comments unsupported")

    with duckdb.connect() as db:
        db.execute(f"ATTACH '{db_path}' AS wh (READ_ONLY)")
        wrapped = ViewsUnsupportedCursor(db)
        one = connection_probe.table_comments(wrapped, "wh", "sales", "orders")
        assert one is not None
        assert one["table"] == "DB orders table comment."
        assert one["columns"]["order_id"] == "DB order_id comment."

        everything = connection_probe.all_comments(wrapped, "wh")
        assert everything is not None
        assert everything["sales"]["orders"]["table"] == "DB orders table comment."
        assert everything["sales"]["orders"]["columns"]["amount"] == "DB amount comment."

        assert connection_probe.table_comments(AllUnsupportedCursor(), "wh", "sales", "orders") is None
        assert connection_probe.all_comments(AllUnsupportedCursor(), "wh") is None


def test_readers_count_projects_when_access_enforcement_is_disabled(env):
    _, client, services, _ = env
    tree_a = create_project(services, "Open A", load_table_bundle(), connections=())
    create_project(services, "Open B", load_table_bundle(), connections=())

    previous = services.engine.enforce_access
    services.engine.enforce_access = False
    try:
        resolved = client.get(f"/api/worktrees/{tree_a['id']}/documentation/resolved?environment=dev").json()
    finally:
        services.engine.enforce_access = previous

    resource = resolved["outputs"]["orders:result"]["resource"]
    assert resource["project_count"] == 2
    assert [item["name"] for item in resource["other_projects"]] == ["Open B"]
