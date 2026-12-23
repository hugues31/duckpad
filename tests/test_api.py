import asyncio
import io
import json
import logging
import threading
import tomllib
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import wait_run

import duckpad
from duckpad.api.http import SESSION_COOKIE, upload_name
from duckpad.app import create_app
from duckpad.builtin_templates import BUILTINS
from duckpad.util import Problem

# Fresh instances have no connection; administrator edits act on this one.
FILES = {
    "id": "files",
    "name": "Files",
    "connector": "folder",
    "environments": {"dev": {"root": ""}, "prod": {"root": ""}},
}


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "instance", watch=False)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        yield client


@pytest.fixture
def worktree(client):
    return client.post("/api/projects", json={"name": "API"}).json()["id"]


@pytest.mark.parametrize("name", ["experiment/", "", "feature//change", "two words", "branch.lock"])
def test_invalid_branch_names_have_actionable_errors_without_creating_worktrees(app, client, worktree, name):
    before = client.get("/api/workspace").json()["worktrees"]
    response = client.post(f"/api/worktrees/{worktree}/branches", json={"name": name})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_branch_name"
    assert client.get("/api/workspace").json()["worktrees"] == before
    projects = app.state.services.projects
    main = projects.get(worktree)
    assert projects.git(main["path"], "branch", "--format=%(refname:short)") == "main"
    assert not list((projects.store.home / "worktrees").glob("*"))

    corrected = client.post(f"/api/worktrees/{worktree}/branches", json={"name": "experiment/my-change"})
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["branch"] == "experiment/my-change"


def test_session_reports_the_packaged_version(client):
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert (
        client.get("/api/session").json()["version"] == duckpad.__version__ == pyproject["project"]["version"]
    )


def test_guided_sql_conversion_quotes_names_and_validates_types_without_writing(client, worktree):
    endpoint = f"/api/worktrees/{worktree}"
    before = client.get(endpoint).json()
    data = {
        "type": "conditions(records)",
        "value": {"column": "order.id", "operator": ">", "value": "12"},
        "schemas": {"records": [{"name": "order.id", "type": "INTEGER"}]},
    }
    response = client.post(endpoint + "/parameter-sql", json=data)
    assert response.status_code == 200, response.text
    assert response.json() == {"sql": '"order.id" > 12'}
    data["value"]["value"] = "bad"
    assert client.post(endpoint + "/parameter-sql", json=data).status_code == 400
    assert client.get(endpoint).json()["commit"] == before["commit"]


def test_project_file_deletion_releases_the_engine_lock(app, client, worktree, monkeypatch):
    services = app.state.services
    project = services.projects.get(worktree)["project"]
    original = services.projects.delete_files

    def delete_files(*args):
        acquired = []

        def other_request():
            available = services.engine.lock.acquire(blocking=False)
            acquired.append(available)
            if available:
                services.engine.lock.release()

        thread = threading.Thread(target=other_request)
        thread.start()
        thread.join(5)
        assert acquired == [True]
        assert services.store.get("project", project) is None
        original(*args)

    monkeypatch.setattr(services.projects, "delete_files", delete_files)
    response = client.delete(f"/api/projects/{project}")
    assert response.status_code == 200, response.text


def test_run_list_is_bounded_and_cursors_preserve_detail(app, client, worktree):
    store = app.state.services.store
    tree = app.state.services.projects.get(worktree)
    for index in range(53):
        identity = f"run_{index:03}"
        store.put(
            "run",
            identity,
            {
                "id": identity,
                "project": tree["project"],
                "worktree": worktree,
                "environment": "dev",
                "started": "2026-01-01T00:00:00Z",
                "status": "success",
                "definitions": {"source": "SELECT 1;"},
                "nodes": {},
                "connections": {},
            },
        )
    response = client.get("/api/runs", params={"worktree": worktree})
    assert response.status_code == 200
    assert len(response.json()) == 50
    assert "definitions" not in response.json()[0]
    second = client.get(
        "/api/runs", params={"worktree": worktree, "cursor": response.headers["X-Next-Cursor"]}
    )
    assert len(second.json()) == 3
    assert "X-Next-Cursor" not in second.headers
    assert len({run["id"] for run in response.json() + second.json()}) == 53
    assert client.get("/api/runs/run_052/definitions").json()["templates"] == {"source": "SELECT 1;"}
    for params in ({"limit": 0}, {"limit": 101}, {"cursor": "invalid"}):
        assert client.get("/api/runs", params=params).status_code == 422


def test_project_activity_returns_latest_run_summary_only_for_visible_projects(app, client, worktree):
    store, projects = app.state.services.store, app.state.services.projects
    tree = projects.get(worktree)
    assert client.get("/api/projects").json()[0]["last_run"] is None
    for index, status in enumerate(("success", "failed")):
        store.put(
            "run",
            f"run_{index}",
            {
                "id": f"run_{index}",
                "project": tree["project"],
                "worktree": worktree,
                "environment": "dev",
                "status": status,
                "started": f"2026-01-0{index + 1}T00:00:00Z",
                "connections": {"private": "must not be listed"},
                "nodes": {},
            },
        )
    activity = client.get("/api/projects").json()[0]
    assert activity["updated"] == projects.git(tree["path"], "log", "-1", "--format=%cI")
    assert activity["last_run"] == {
        "id": "run_1",
        "status": "failed",
        "environment": "dev",
        "started": "2026-01-02T00:00:00Z",
    }
    app.state.auth.create_user("outsider", "outsider-password")
    token = app.state.auth.login("outsider", "outsider-password")
    client.cookies.clear()
    assert client.get("/api/projects", headers={"Authorization": "Bearer " + token}).json() == []


def test_named_example_populates_an_independent_project(client, worktree):
    before = client.get(f"/api/worktrees/{worktree}").json()
    response = client.post("/api/example", json={"name": "  Revenue lab  "})
    assert response.status_code == 200, response.text
    example = response.json()
    snapshot = client.get(f"/api/worktrees/{example['id']}").json()
    workspace = client.get("/api/workspace").json()
    project = next(item for item in workspace["projects"] if item["id"] == example["project"])
    assert project["name"] == snapshot["bundle"]["flow"]["name"] == "Revenue lab"
    assert snapshot["bundle"]["flow"]["nodes"]
    assert snapshot["bundle"]["components"]
    connection = next(
        item for item in workspace["catalog"]["connections"] if item["id"] == "sample_" + example["project"]
    )
    for environment in ("dev", "prod"):
        folder = Path(connection["environments"][environment]["root"])
        assert example["project"] in folder.parts
        assert (folder / "orders.csv").is_file()
        assert (folder / "customers.parquet").is_file()
        assert (
            folder / "channel_fees.csv"
        ).read_text() == "channel,fee_rate\nWeb,0.03\nRetail,0.0\nPartner,0.15\n"
    unchanged = client.get(f"/api/worktrees/{worktree}").json()
    assert unchanged["commit"] == before["commit"]
    assert unchanged["bundle"]["flow"]["nodes"] == []


def test_example_runs_its_checks_messages_and_variables(app, client):
    example = client.post("/api/example", json={}).json()
    snapshot = client.get(f"/api/worktrees/{example['id']}").json()
    assert snapshot["diagnostics"] == []
    assert [view["name"] for view in snapshot["bundle"]["views"]["validated:orders"]] == ["Orders to review"]
    # The ranked output of Regional revenue, stored inside the instance, has a chart.
    assert list(snapshot["bundle"]["charts"]) == ["report::rank:result"]
    response = client.post(f"/api/worktrees/{example['id']}/runs", json={"environment": "dev"})
    run = wait_run(app.state.services.store, response.json(), timeout=120)
    assert run["status"] == "success"
    # The only warning is the review test; other tests pass and messages are informative.
    assert run["warning_count"] == 1
    outcomes = {
        (node, item["origin"].get("name") or item["message"]): item.get("status") or item["level"]
        for node, result in run["nodes"].items()
        for item in result.get("results") or []
    }
    assert outcomes == {
        ("enriched", "every_order_matched"): "ok",
        ("net", "every_order_matched"): "ok",
        ("period", "single_month"): "ok",
        ("validated", "order_id_unique"): "ok",
        ("validated", "amount_positive"): "ok",
        ("validated", "large_order_review"): "warning",
        ("validated", "107 paid orders kept, 13 excluded"): "info",
        ("report::rank", "South leads with 25.7% of revenue"): "info",
        ("premium::rank", "South leads with 27.3% of revenue"): "info",
        ("export", "report_not_empty"): "ok",
        ("export_premium", "report_not_empty"): "ok",
    }
    assert {name: value["value"] for name, value in run["variables"].items()} == {
        "high_value_threshold": 300,
        "review_threshold": 450,
        "report_month": "2026-10",
    }
    exports = app.state.services.store.paths.exports(example["id"], "dev")
    assert sorted(path.name for path in exports.glob("*.csv")) == [
        "high-value-orders-2026-10.csv",
        "regional-revenue-2026-10.csv",
    ]


@pytest.mark.parametrize("body", [None, {}])
def test_example_shortcut_retains_its_default_name(client, body):
    response = client.post("/api/example", json=body)
    assert response.status_code == 200, response.text
    project_id = response.json()["project"]
    project = next(
        item for item in client.get("/api/workspace").json()["projects"] if item["id"] == project_id
    )
    assert project["name"] == "Northstar analytics"


@pytest.mark.parametrize("name", ["", "   "])
def test_invalid_example_names_do_not_create_a_project(client, name):
    before = client.get("/api/workspace").json()
    response = client.post("/api/example", json={"name": name})
    assert response.status_code == 422, response.text
    after = client.get("/api/workspace").json()
    assert after["projects"] == before["projects"]
    assert after["catalog"]["connections"] == before["catalog"]["connections"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("put", "/api/worktrees/{worktree}", {}),
        ("put", "/api/worktrees/{worktree}", {"revision": "r"}),
        ("post", "/api/conflicts/missing/resolve", {}),
        ("post", "/api/worktrees/{worktree}/group", {"revision": "r"}),
    ],
)
def test_malformed_requests_are_client_errors_in_the_problem_format(client, worktree, method, path, body):
    response = client.request(method, path.format(worktree=worktree), json=body)
    assert 400 <= response.status_code < 500, response.text
    assert response.json()["error"]


def test_grouping_inside_an_unknown_component_is_not_found(client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    response = client.post(
        f"/api/worktrees/{worktree}/group",
        json={"revision": snapshot["revision"], "nodes": [], "name": "Group", "parent": "missing"},
    )
    assert response.status_code == 404


ENVIRONMENT_OPERATIONS = [
    ("get", "/status", {}),
    ("get", "/compile/source", {}),
    ("get", "/preview/source", {}),
    ("get", "/exports/export", {}),
    ("get", "/exports/export/download", {"run": "missing"}),
    ("get", "/generations/missing", {}),
    ("post", "/runs", {}),
    ("post", "/lineage", {"dataset": "missing", "row": 0, "column": "value"}),
]


@pytest.mark.parametrize(
    ("suffix", "method"), [("/lineage", "explain"), ("/lineage/rows", "contributing_rows")]
)
def test_an_explanation_stops_when_its_client_disconnects(app, client, worktree, monkeypatch, suffix, method):
    started, stopped = threading.Event(), threading.Event()

    def explain(*args, canceled, **kwargs):
        started.set()
        if canceled.wait(10):
            stopped.set()
        raise Problem("Lineage interrupted", 409)

    monkeypatch.setattr(app.state.services.lineage, method, explain)
    body = {"environment": "dev", "dataset": "d", "row": 0, "column": "c", "input_dataset": "d"}
    messages = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

    async def receive():
        if messages:
            return messages.pop()
        # The client leaves once the explanation runs.
        await asyncio.to_thread(started.wait, 10)
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    path = f"/api/worktrees/{worktree}{suffix}"
    cookie = f"{SESSION_COOKIE}={client.cookies[SESSION_COOKIE]}".encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"), (b"cookie", cookie)],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))
    assert started.is_set()
    assert stopped.is_set()


@pytest.mark.parametrize(("method", "suffix", "data"), ENVIRONMENT_OPERATIONS)
def test_environment_is_required_before_dispatch(app, client, worktree, monkeypatch, method, suffix, data):
    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("A request without an environment reached execution services")

    services = app.state.services
    for name in (
        "statuses",
        "compile",
        "preview",
        "export_result",
        "open_export",
        "generation_valid",
        "launch",
    ):
        monkeypatch.setattr(services.engine, name, unexpected_dispatch)
    monkeypatch.setattr(services.lineage, "explain", unexpected_dispatch)
    response = client.request(
        method,
        f"/api/worktrees/{worktree}{suffix}",
        **{
            "params" if method == "get" else "json": data,
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]
    assert response.json()["detail"] == [
        {
            "location": "query.environment" if method == "get" else "body.environment",
            "message": "Field required",
        }
    ]
    assert services.store.all("run") == []
    assert services.engine.pool.contexts == {}


@pytest.fixture
def environment_pipeline(client, worktree):
    path = f"/api/worktrees/{worktree}"
    snapshot = client.get(path).json()
    bundle = snapshot["bundle"]
    bundle["templates"]["source"] = "-- @output result\nSELECT 42 AS value;"
    bundle["templates"]["export_csv"] = BUILTINS["export_csv"]
    bundle["flow"]["nodes"] = [
        {"id": "source", "template": "source", "params": {}},
        {"id": "export", "template": "export_csv", "params": {"destination": "values.csv"}},
    ]
    bundle["flow"]["edges"] = [
        {
            "id": "edge",
            "source": "source",
            "source_handle": "result",
            "target": "export",
            "target_handle": "source",
        }
    ]
    response = client.put(path, json={"revision": snapshot["revision"], "bundle": bundle})
    assert response.status_code == 200, response.text
    return path


@pytest.mark.parametrize("environment", ["dev", ""])
@pytest.mark.parametrize(("method", "suffix", "data"), ENVIRONMENT_OPERATIONS)
def test_deleted_and_unknown_environments_are_not_found(
    app, client, environment_pipeline, environment, method, suffix, data
):
    assert client.delete("/api/environments/dev").status_code == 200
    response = client.request(
        method,
        environment_pipeline + suffix,
        **{
            "params" if method == "get" else "json": {**data, "environment": environment},
        },
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"] == "Unknown environment"
    assert app.state.services.store.all("run") == []
    assert app.state.services.engine.pool.contexts == {}


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_execution_and_results_use_the_explicit_environment(app, client, environment_pipeline, environment):
    path = environment_pipeline
    if environment == "prod":
        assert client.delete("/api/environments/dev").status_code == 200
    params = {"environment": environment}
    response = client.post(path + "/runs", json=params)
    assert response.status_code == 200, response.text
    run = wait_run(app.state.services.store, response.json())
    assert run["status"] == "success", run
    assert run["environment"] == environment
    status = client.get(path + "/status", params=params)
    assert status.status_code == 200
    assert status.json()["nodes"]["source"]["outputs"]["result"]["status"] == "valid"
    compiled = client.get(path + "/compile/source", params=params)
    assert compiled.status_code == 200
    assert "42" in compiled.json()[0]["sql"]
    preview = client.get(path + "/preview/source", params=params)
    assert preview.status_code == 200
    result = preview.json()
    assert result["environment"] == environment
    assert result["rows"][0]["values"] == [42]
    assert client.get(path + f"/generations/{result['id']}", params=params).json() == {"valid": True}
    lineage = client.post(
        path + "/lineage",
        json={
            **params,
            "dataset": result["id"],
            "row": result["rows"][0]["id"],
            "column": "value",
        },
    )
    assert lineage.status_code == 200, lineage.text
    assert lineage.json()["value"] == 42
    assert lineage.json()["complete"]
    exported = client.get(path + "/exports/export", params=params)
    assert exported.status_code == 200
    assert exported.json()["status"] == "available"
    downloaded = client.get(path + "/exports/export/download", params={**params, "run": run["id"]})
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.text.splitlines() == ["value", "42"]


def test_connection_creation_rejects_duplicates_without_overwriting_secrets(app, client):
    connection = {
        "id": "warehouse",
        "name": "Warehouse",
        "connector": "oracle",
        "environments": {
            "dev": {"user": "reader", "password": "dev-secret", "dsn": "dev-db"},
            "prod": {"user": "reader", "password": "prod-secret", "dsn": "prod-db"},
        },
    }
    created = client.put("/api/catalog/connection?create=true", json=connection)
    assert created.status_code == 200, created.text
    store = app.state.services.store
    original = store.get("connection", "warehouse")
    duplicate = {**connection, "name": "Replacement", "environments": {"dev": {"password": "new-secret"}}}
    response = client.put("/api/catalog/connection?create=true", json=duplicate)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "connection_exists"
    assert store.get("connection", "warehouse") == original
    assert client.get("/api/catalog").json() == created.json()

    public = next(c for c in created.json()["connections"] if c["id"] == "warehouse")
    assert public["environments"]["dev"]["password"] == "••••"
    assert public["environments"]["prod"]["password"] == "••••"
    public["name"] = "Renamed warehouse"
    updated = client.put("/api/catalog/connection?create=false", json=public)
    assert updated.status_code == 200, updated.text
    assert store.get("connection", "warehouse") == {**original, "name": "Renamed warehouse"}
    public["environments"]["prod"]["password"] = "rotated-secret"
    assert client.put("/api/catalog/connection?create=false", json=public).status_code == 200
    saved = store.get("connection", "warehouse")
    assert saved["environments"]["prod"]["password"] == "rotated-secret"
    assert saved["environments"]["dev"]["password"] == "dev-secret"


@pytest.mark.parametrize("create", [True, False], ids=["create", "update"])
@pytest.mark.parametrize(
    ("kind", "changes", "field"),
    [
        ("connector", {"parameters": [None]}, "parameters[0]"),
        ("connector", {"parameters": ["oops"]}, "parameters[0]"),
        ("connector", {"capabilities": None}, "capabilities"),
        ("connector", {"extensions": [None]}, "extensions[0]"),
        ("connector", {"init_sql": 3}, "init_sql"),
        ("connection", {"environments": {"dev": None}}, "environments.dev"),
        *[
            ("connector", {field: None}, field)
            for field in ("id", "name", "family", "parameters", "extensions")
        ],
        ("connector", {"description": []}, "description"),
        ("connector", {"compatibility": {}}, "compatibility"),
        ("connector", {"parameters": {}}, "parameters"),
        ("connector", {"parameters": "oops"}, "parameters"),
        *[
            ("connector", {"parameters": [{field: value}]}, f"parameters[0].{field}")
            for field, value in (
                ("name", []),
                ("type", None),
                ("secret", "false"),
                ("label", 3),
                ("description", None),
            )
        ],
        ("connector", {"capabilities": "read"}, "capabilities"),
        ("connector", {"capabilities": [{}]}, "capabilities[0]"),
        ("connector", {"extensions": "httpfs"}, "extensions"),
        ("connector", {"extensions": ["httpfs"]}, "extensions[0]"),
        ("connector", {"extensions": [{"name": None}]}, "extensions[0].name"),
        ("connector", {"extensions": [{"name": "httpfs", "repository": []}]}, "extensions[0].repository"),
        ("connection", {"id": []}, "id"),
        ("connection", {"name": False}, "name"),
        ("connection", {"connector": {}}, "connector"),
        ("connection", {"environments": []}, "environments"),
        ("connection", {"environments": {"dev": []}}, "environments.dev"),
        ("connection", {"environments": {"dev": "oops"}}, "environments.dev"),
        ("connection", {"secret_fields": [None]}, "secret_fields[0]"),
        ("connection", {"name": None}, "name"),
    ],
)
def test_malformed_catalog_edits_name_the_field_and_leave_storage_unchanged(
    app, client, create, kind, changes, field
):
    definition = {"id": "custom", "name": "Custom", "family": "database"}
    body = definition if kind == "connector" else FILES
    if not create:
        response = client.put(f"/api/catalog/{kind}?create=true", json=body)
        assert response.status_code == 200, response.text
    store = app.state.services.store
    before = {entity: store.all(entity) for entity in ("connector", "connection")}
    public = client.get("/api/catalog").json()
    response = client.put(f"/api/catalog/{kind}", params={"create": create}, json={**body, **changes})
    assert response.status_code == 422, response.text
    assert f"{kind}.{field} must be" in response.json()["error"]
    assert {entity: store.all(entity) for entity in before} == before
    assert client.get("/api/catalog").json() == public


@pytest.mark.parametrize("create", [True, False], ids=["create", "update"])
@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({**FILES, "description": "Files"}, "Unknown connection fields: description"),
        ({key: value for key, value in FILES.items() if key != "name"}, "connection.name must be a string"),
    ],
    ids=["unknown-field", "no-name"],
)
def test_connections_without_a_name_or_with_unknown_fields_are_rejected(app, client, create, body, message):
    if not create:
        assert client.put("/api/catalog/connection?create=true", json=FILES).status_code == 200
    before = app.state.services.store.all("connection")
    response = client.put("/api/catalog/connection", params={"create": create}, json=body)
    assert response.status_code == 422, response.text
    assert message in response.json()["error"]
    assert app.state.services.store.all("connection") == before


@pytest.mark.parametrize("changes", [{"environments": {"dev": None}}, {"id": []}])
def test_malformed_connection_probe_is_rejected_before_execution(app, client, monkeypatch, changes):
    def unexpected_probe(*args, **kwargs):
        pytest.fail("Malformed connections must not start a probe")

    monkeypatch.setattr("duckpad.connection_probe.run", unexpected_probe)
    before = client.get("/api/catalog").json()
    response = client.post(
        "/api/catalog/connection/test", json={"connection": {**FILES, **changes}, "environment": "dev"}
    )
    assert response.status_code == 422, response.text
    assert (
        "connection.environments.dev" if "environments" in changes else "connection.id"
    ) in response.json()["error"]
    assert client.get("/api/catalog").json() == before
    assert app.state.services.store.all("connection") == []


@pytest.mark.parametrize("query", ["", "?create=false"])
def test_connection_update_rejects_unknown_identifiers(app, client, query):
    assert client.put("/api/catalog/connection?create=true", json=FILES).status_code == 200
    original = client.get("/api/catalog").json()
    connection = {**original["connections"][0], "id": "missing"}
    response = client.put("/api/catalog/connection" + query, json=connection)
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "connection_missing"
    assert app.state.services.store.get("connection", "missing") is None
    assert client.get("/api/catalog").json() == original


def test_connection_switch_filters_parameters_in_every_environment(app, client):
    connection = {
        "id": "switch_connector",
        "name": "Switch connector",
        "connector": "s3",
        "environments": {
            env: {"key_id": f"{env}-key", "secret": f"{env}-secret", "region": f"{env}-region"}
            for env in ("dev", "prod")
        },
    }
    assert client.put("/api/catalog/connection?create=true", json=connection).status_code == 200
    public = client.get("/api/catalog").json()
    connection = next(c for c in public["connections"] if c["id"] == "switch_connector")
    connection["connector"] = "folder"
    for env, values in connection["environments"].items():
        values["root"] = f"data/{env}"
    expected = {env: {"root": f"data/{env}"} for env in ("dev", "prod")}
    # Another connector declaring root keeps the values entered for it.
    archive = {**app.state.services.catalog.connector("folder"), "id": "archive", "name": "Archive"}
    assert client.put("/api/catalog/connector", json=archive).status_code == 200
    for connector in ("folder", "archive"):
        connection["connector"] = connector
        response = client.put("/api/catalog/connection", json=connection)
        assert response.status_code == 200, response.text
        saved = app.state.services.store.get("connection", "switch_connector")
        assert saved["environments"] == expected
        connection = next(c for c in response.json()["connections"] if c["id"] == "switch_connector")
        assert connection["environments"] == expected


@pytest.fixture
def executed_projects(app, client):
    assert client.put("/api/catalog/connection?create=true", json=FILES).status_code == 200
    worktrees = []
    for name in ("Edited project", "Other project"):
        worktree = client.post("/api/projects", json={"name": name}).json()
        path = f"/api/worktrees/{worktree['id']}"
        snapshot = client.get(path).json()
        bundle = snapshot["bundle"]
        bundle["templates"]["source"] = "-- @output result\nSELECT 42 AS value;"
        bundle["templates"]["double"] = (
            "-- @input source\n-- @output result\nSELECT value * 2 AS value FROM {{ source }};"
        )
        bundle["flow"]["nodes"] = [
            {"id": "source", "template": "source", "params": {}},
            {"id": "double", "template": "double", "params": {}},
        ]
        bundle["flow"]["edges"] = [
            {
                "id": "edge",
                "source": "source",
                "source_handle": "result",
                "target": "double",
                "target_handle": "source",
            }
        ]
        response = client.put(path, json={"revision": snapshot["revision"], "bundle": bundle})
        assert response.status_code == 200, response.text
        response = client.post(path + "/runs", json={"environment": "dev"})
        assert response.status_code == 200, response.text
        assert wait_run(app.state.services.store, response.json())["status"] == "success"
        preview = client.get(path + "/preview/double?environment=dev").json()
        assert preview["status"] == "valid"
        assert preview["rows"][0]["values"] == [84]
        worktrees.append(worktree)
    return worktrees


def admin_records(app):
    """Unredacted catalog storage, and every project's memberships and connection grants."""
    store, access = app.state.services.store, app.state.access
    return {
        **{kind: store.items(kind) for kind in ("connector", "connection", "settings")},
        "access": [(p["id"], access.record(p["id"])) for p in store.all("project")],
    }


def admin_state(app, client, worktrees):
    """Include unredacted storage and every computed node, not just public metadata."""
    state = admin_records(app)
    for worktree in worktrees:
        for suffix in ("status", "preview/source", "preview/double"):
            path = f"/api/worktrees/{worktree['id']}/{suffix}"
            response = client.get(path, params={"environment": "dev"})
            assert response.status_code == 200, response.text
            state[path] = response.json()
    return state


def assert_rejected_admin_edit(app, client, worktrees, method, path, body, status):
    before = admin_state(app, client, worktrees)
    response = client.request(method, path, json=body)
    assert response.status_code == status, response.text
    assert admin_state(app, client, worktrees) == before


@pytest.mark.parametrize(
    ("kind", "body", "status"),
    [
        ("unknown", {"id": "local"}, 404),
        ("connector", {"id": "../invalid"}, 400),
        ("connector", {"id": "custom", "family": "database", "init_sql": "ATTACH"}, 400),
        ("connector", {"id": "custom", "family": "database", "parameters": [{"name": "alias"}]}, 400),
        ("connection", {"id": "files", "name": "Files", "connector": "missing", "environments": {}}, 400),
        ("connection", {"id": "files", "name": "Files", "connector": "folder"}, 400),
    ],
)
def test_invalid_catalog_save_preserves_results(app, client, executed_projects, kind, body, status):
    assert_rejected_admin_edit(app, client, executed_projects, "PUT", f"/api/catalog/{kind}", body, status)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/catalog/unknown/local", 404),
        # A connector that connections still use.
        ("/api/catalog/connector/archive", 409),
    ],
)
def test_invalid_catalog_deletion_preserves_results(app, client, executed_projects, path, status):
    # Stored directly, so that the executed results stay current.
    store, catalog = app.state.services.store, app.state.services.catalog
    store.put("connector", "archive", {**catalog.connector("folder"), "id": "archive", "name": "Archive"})
    connection = {"id": "archived", "name": "Archived", "connector": "archive", "environments": {}}
    store.put("connection", "archived", catalog.check("connection", connection, create=True))
    assert_rejected_admin_edit(app, client, executed_projects, "DELETE", path, None, status)


def test_invalid_connection_grants_preserve_results(app, client, executed_projects):
    path = f"/api/projects/{executed_projects[0]['project']}/connections"
    body = {"connections": ["files", "missing"]}
    assert_rejected_admin_edit(app, client, executed_projects, "PUT", path, body, 400)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/api/catalog/connector", {"id": "custom", "name": "Updated", "family": "database"}),
        ("POST", "/api/catalog/connector/folder/reset", None),
        ("PUT", "/api/catalog/connection", {**FILES, "name": "Renamed files"}),
        ("PUT", "/api/projects/{project}/connections", {"connections": ["files"]}),
    ],
)
@pytest.mark.parametrize("active", [False, True])
def test_catalog_edits_and_new_grants_keep_results_even_during_runs(
    app, client, executed_projects, method, path, body, active
):
    """Sessions take new settings, credentials and grants at their next run."""
    engine = app.state.services.engine
    path = path.format(project=executed_projects[0]["project"])
    if path.endswith("/reset"):
        # Store an override directly, so that results from before it stay current.
        services = app.state.services
        services.store.put("connector", "folder", {**services.catalog.connector("folder"), "name": "Shared"})
    before = admin_state(app, client, executed_projects)
    if active:
        engine.active[executed_projects[0]["id"]] = {"id": "active"}
    try:
        response = client.request(method, path, json=body)
    finally:
        engine.active.clear()
    assert response.status_code == 200, response.text
    after = admin_records(app)
    assert any(after[kind] != before[kind] for kind in after)
    for key, value in admin_state(app, client, executed_projects).items():
        if key.startswith("/api/worktrees/"):
            assert value == before[key], key


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("DELETE", "/api/catalog/connection/files", None),
        ("PUT", "/api/projects/{project}/connections", {"connections": []}),
    ],
)
@pytest.mark.parametrize("active", [False, True])
def test_revocations_close_the_sessions_of_granted_projects_only_when_idle(
    app, client, executed_projects, method, path, body, active
):
    granted, other = executed_projects
    access = app.state.access
    access.grant_connections(granted["project"], ["files"])
    engine = app.state.services.engine
    path = path.format(project=granted["project"])
    if active:
        engine.active[granted["id"]] = {"id": "active"}
        try:
            assert_rejected_admin_edit(app, client, executed_projects, method, path, body, 409)
        finally:
            engine.active.clear()
        return
    before = admin_state(app, client, executed_projects)
    # A run elsewhere does not delay the revocation.
    engine.active[other["id"]] = {"id": "active"}
    try:
        response = client.request(method, path, json=body)
    finally:
        engine.active.clear()
    assert response.status_code == 200, response.text
    assert access.record(granted["project"])["connections"] == []
    base = f"/api/worktrees/{granted['id']}"
    assert client.get(base + "/status?environment=dev").json()["nodes"] == {}
    assert client.get(base + "/preview/double?environment=dev").status_code == 404
    for suffix in ("status", "preview/source", "preview/double"):
        key = f"/api/worktrees/{other['id']}/{suffix}"
        assert client.get(key, params={"environment": "dev"}).json() == before[key]


def test_a_refused_connection_deletion_closes_no_session(app, client, executed_projects):
    """A run in one granted project refuses the deletion before any other project loses its results."""
    for item in executed_projects:
        app.state.access.grant_connections(item["project"], ["files"])
    engine = app.state.services.engine
    engine.active[executed_projects[-1]["id"]] = {"id": "active"}
    try:
        assert_rejected_admin_edit(
            app, client, executed_projects, "DELETE", "/api/catalog/connection/files", None, 409
        )
    finally:
        engine.active.clear()


def test_environment_metadata_preserves_connections_and_survives_catalog_reload(app, client, worktree):
    from duckpad.catalog import Catalog

    store = app.state.services.store
    original = client.get("/api/workspace").json()["catalog"]
    assert [e["confirm_before_run"] for e in original["environment_details"]] == [False, True]
    before = client.get(f"/api/worktrees/{worktree}").json()["commit"]
    settings = {"label": " Production ", "color": "#123abc", "confirm_before_run": True}
    response = client.put("/api/environments/prod", json=settings)
    assert response.status_code == 200, response.text
    environment = {**settings, "label": "Production", "id": "prod", "feeds_catalog": True}
    assert response.json()["environment_details"][1] == environment
    assert response.json()["connections"] == original["connections"]
    assert client.get(f"/api/worktrees/{worktree}").json()["commit"] == before
    assert Catalog(store).environment("prod") == environment


def test_environment_creation_deletion_and_recreation_do_not_copy_secrets(app, client):
    assert client.put("/api/catalog/connection?create=true", json=FILES).status_code == 200
    settings = {"id": "qa", "label": "Quality assurance", "color": "#345678", "confirm_before_run": True}
    response = client.post("/api/environments", json=settings)
    assert response.status_code == 200, response.text
    assert response.json()["connections"][0]["environments"]["qa"] == {}
    assert client.post("/api/environments", json=settings).status_code == 409
    store = app.state.services.store
    connection = store.get("connection", "files")
    connection["environments"]["qa"] = {"root": "private-connection-value"}
    store.put("connection", "files", connection)
    worktree = app.state.services.projects.create("Historical environment")
    store.put(
        "run",
        "historic",
        {
            "project": worktree["project"],
            "worktree": worktree["id"],
            "environment": "qa",
            "status": "success",
            "started": "2026-01-01T00:00:00Z",
        },
    )
    response = client.delete("/api/environments/qa")
    assert response.status_code == 200
    assert "qa" not in response.json()["environments"]
    assert "qa" not in store.get("connection", "files")["environments"]
    assert store.get("run", "historic")["environment"] == "qa"
    assert client.delete("/api/environments/qa").status_code == 404
    assert client.post("/api/environments", json=settings).status_code == 200
    assert store.get("connection", "files")["environments"]["qa"] == {}
    assert client.delete("/api/environments/qa").status_code == 200
    assert client.delete("/api/environments/prod").status_code == 200
    assert client.delete("/api/environments/dev").status_code == 409


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "../escape"},
        {"id": ""},
        {"label": " "},
        {"label": "x" * 81},
        {"color": "red"},
        {"color": "#12345g"},
        {"confirm_before_run": "false"},
    ],
)
def test_invalid_environment_settings_leave_catalog_unchanged(client, changes):
    original = client.get("/api/workspace").json()["catalog"]
    settings = {"id": "qa", "label": "QA", "color": "#abcdef", "confirm_before_run": False}
    response = client.post("/api/environments", json={**settings, **changes})
    assert response.status_code == 422, response.text
    assert client.get("/api/workspace").json()["catalog"] == original


def test_ui_runs_require_current_environment_confirmation_each_time(app, client, worktree):
    store, engine = app.state.services.store, app.state.services.engine
    body = {"environment": "prod", "entry_point": "ui"}
    path = f"/api/worktrees/{worktree}/runs"
    for _ in range(2):
        count = len(store.all("run"))
        response = client.post(path, json=body)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "confirmation_required"
        assert [item["id"] for item in response.json()["detail"]["environments"]] == ["prod"]
        assert len(store.all("run")) == count
        assert not engine.active
        response = client.post(path, json={**body, "confirmed": True})
        assert response.status_code == 200, response.text
        wait_run(store, response.json())
    # Turning the option on affects already-open clients, even for a node run.
    settings = {"label": "Development", "color": "#abcdef", "confirm_before_run": True}
    assert client.put("/api/environments/dev", json=settings).status_code == 200
    assert (
        client.post(path, json={"environment": "dev", "entry_point": "ui", "node": "source"}).status_code
        == 409
    )
    assert (
        client.put("/api/environments/dev", json={**settings, "confirm_before_run": False}).status_code == 200
    )
    response = client.post(path, json={"environment": "dev", "entry_point": "ui"})
    assert response.status_code == 200
    wait_run(store, response.json())
    # Programmatic clients retain their explicit, non-interactive launch contract.
    response = client.post(path, json={"environment": "prod"})
    assert response.status_code == 200
    wait_run(store, response.json())


def test_deleting_environment_during_execution_keeps_configuration(app, client, worktree):
    engine = app.state.services.engine
    original = client.get("/api/workspace").json()["catalog"]
    engine.active[worktree] = {"id": "active"}
    try:
        response = client.delete("/api/environments/prod")
        assert response.status_code == 409
        assert client.get("/api/workspace").json()["catalog"] == original
    finally:
        engine.active.clear()


def test_library_lists_components_without_a_name(client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    files = {**snapshot["files"], "components/unnamed.json": '{"nodes": [], "edges": []}\n'}
    saved = client.put(f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "files": files})
    assert saved.status_code == 200, saved.text
    items = client.get("/api/library").json()
    assert {"kind": "components", "id": "unnamed", "name": "unnamed"}.items() <= next(
        item for item in items if item["id"] == "unnamed"
    ).items()


def test_library_includes_definition_metadata(client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    files = {
        **snapshot["files"],
        "templates/regional_filter.sql": (
            "-- @label Regional filter\n"
            "-- @description Keep rows above a regional threshold.\n"
            "-- @icon filter\n"
            "-- @color teal\n"
            "-- @input orders\n"
            "-- @output kept\n"
            "-- @param minimum: number = 100\n"
            "SELECT * FROM {{ orders }} WHERE amount >= {{ minimum }};\n"
        ),
        "templates/score.py": (
            "import duckpad as dp\n\n\n"
            'class Score(dp.Node, label="Score orders", color="purple"):\n'
            '    """Add a Python score."""\n'
            "    weight: float = 1.5\n"
            "    def run(self, orders: dp.Relation) -> dp.Relation:\n"
            "        return orders\n"
        ),
        "components/nested_py.json": json.dumps(
            {
                "name": "Nested scorer",
                "description": "Applies the Python scorer.",
                "nodes": [
                    {
                        "id": "step_1",
                        "language": "python",
                        "template": "score.py",
                        "params": {},
                        "position": {"x": 0, "y": 0},
                    }
                ],
                "edges": [],
                "inputs": {"orders": {"node": "step_1", "port": "orders"}},
                "outputs": {"scored": {"node": "step_1", "port": "result"}},
                "parameters": {"weight": {"type": "number", "default": 1.5}},
            }
        ),
        "components/outer_report.json": json.dumps(
            {
                "name": "Outer report",
                "description": "Wraps the nested Python component.",
                "nodes": [
                    {
                        "id": "inner",
                        "component": "nested_py",
                        "params": {},
                        "position": {"x": 0, "y": 0},
                    },
                    {
                        "id": "fmt",
                        "template": "regional_filter",
                        "params": {},
                        "position": {"x": 200, "y": 0},
                    },
                ],
                "edges": [],
                "inputs": {"raw": {"node": "inner", "port": "orders"}},
                "outputs": {"final": {"node": "fmt", "port": "kept"}},
                "parameters": {},
            }
        ),
        # A linked built-in is in every palette already; an edited one is the project's own.
        "templates/filter.sql": BUILTINS["filter"],
        "templates/sort.sql": BUILTINS["sort"] + "\n-- Edited in this project.\n",
    }
    saved = client.put(f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "files": files})
    assert saved.status_code == 200, saved.text
    by_id = {item["id"]: item for item in client.get("/api/library").json()}
    assert "filter" not in by_id
    assert "sort" in by_id
    assert by_id["regional_filter"]["name"] == "Regional filter"
    assert by_id["regional_filter"]["definition"] == {
        "label": "Regional filter",
        "description": "Keep rows above a regional threshold.",
        "icon": "filter",
        "color": "teal",
        "writes_external": False,
        "inputs": ["orders"],
        "outputs": ["kept"],
        "parameters": [{"name": "minimum", "type": "number", "base": "number", "default": 100}],
        "language": "sql",
    }
    assert {
        "label": "Score orders",
        "description": "Add a Python score.",
        "color": "purple",
        "language": "python",
        "inputs": ["orders"],
        "outputs": ["result"],
    }.items() <= by_id["score.py"]["definition"].items()
    outer = by_id["outer_report"]["definition"]
    assert {
        "name": "Outer report",
        "description": "Wraps the nested Python component.",
    }.items() <= outer.items()
    assert list(outer["inputs"]) == ["raw"] and list(outer["outputs"]) == ["final"]
    assert [node["id"] for node in outer["nodes"]] == ["inner", "fmt"]


def test_logout_revokes_a_bearer_token(app):
    with TestClient(app) as client:
        login = client.post(
            "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
        )
        client.cookies.clear()
        headers = {"Authorization": f"Bearer {login.cookies[SESSION_COOKIE]}"}
        assert client.get("/api/session", headers=headers).status_code == 200
        assert client.post("/api/logout", headers=headers).status_code == 200
        assert client.get("/api/session", headers=headers).status_code == 401


def test_project_zip_contains_only_saved_declarative_files(app, client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    path = Path(snapshot["worktree"]["path"])
    (path / ".env").write_text("PRIVATE_VALUE=not-for-export\n")
    (path / "data").mkdir()
    (path / "data" / "input.csv").write_text("id\n1\n")
    (path / "notes.txt").write_text("Unrelated local file")
    # An external edit still being written must not leak into a saved download.
    (path / "flow.json").write_text("{")
    response = client.get(f"/api/worktrees/{worktree}/archive.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="duckpad-project.zip"'
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert {name: archive.read(name).decode("utf-8") for name in archive.namelist()} == snapshot["files"]


def test_project_zip_exports_selected_branch_and_invalid_saved_content(client, worktree):
    branch = client.post(f"/api/worktrees/{worktree}/branches", json={"name": "code-export"}).json()["id"]
    snapshot = client.get(f"/api/worktrees/{branch}").json()
    files = {
        **snapshot["files"],
        "flow.json": "{",
        "templates/unicode.sql": "SELECT '東京';\n",
        "README.md": "# Exported context\n\nMarkdown travels with the project.\n",
        "pyproject.toml": snapshot["files"]["pyproject.toml"] + "\n# Project dependencies\n",
    }
    files["components/report.json"] = '{"nodes": [], "edges": []}\n'
    saved = client.put(f"/api/worktrees/{branch}", json={"revision": snapshot["revision"], "files": files})
    assert saved.status_code == 200, saved.text
    assert saved.json()["diagnostics"]
    response = client.get(f"/api/worktrees/{branch}/archive.zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert {name: archive.read(name).decode("utf-8") for name in archive.namelist()} == files
    main = client.get(f"/api/worktrees/{worktree}/archive.zip")
    with zipfile.ZipFile(io.BytesIO(main.content)) as archive:
        assert archive.read("flow.json").decode() == snapshot["files"]["flow.json"]
        assert "templates/unicode.sql" not in archive.namelist()
    assert client.get("/api/worktrees/missing/archive.zip").status_code == 404


def project_zip(files, prefix=""):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(prefix + name, content)
    return output.getvalue()


def import_zip(client, data, name=None):
    return client.post(
        "/api/projects/import",
        files={"file": ("project.zip", data, "application/zip")},
        data={} if name is None else {"name": name},
    )


def test_downloaded_zip_imports_as_an_independent_project(app, client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    flow = json.loads(snapshot["files"]["flow.json"])
    flow["nodes"] = [
        {"id": "city", "template": "city", "label": "City", "params": {}, "position": {"x": 0, "y": 0}}
    ]
    files = {
        **snapshot["files"],
        "flow.json": json.dumps(flow),
        "templates/city.sql": "-- @label City\n-- @output result\nSELECT '東京' AS city;\n",
        "README.md": "# Imported context\n\nMarkdown travels with the project.\n",
    }
    saved = client.put(f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "files": files})
    assert saved.status_code == 200, saved.text
    source = saved.json()
    response = import_zip(client, client.get(f"/api/worktrees/{worktree}/archive.zip").content)
    assert response.status_code == 200, response.text
    imported = response.json()
    assert imported["project"] != source["worktree"]["project"]
    assert imported["warnings"] == {"connections": [], "files": []}
    copy = client.get(f"/api/worktrees/{imported['id']}").json()
    assert copy["diagnostics"] == []
    assert copy["role"] == "admin"
    assert copy["bundle"]["flow"] == {**source["bundle"]["flow"], "id": imported["project"]}
    assert {name: text for name, text in copy["files"].items() if name != "flow.json"} == {
        name: text for name, text in source["files"].items() if name != "flow.json"
    }
    project = next(
        p for p in client.get("/api/workspace").json()["projects"] if p["id"] == imported["project"]
    )
    assert project["name"] == "API"
    settings = client.get(f"/api/projects/{imported['project']}/settings").json()
    assert settings["connections"] == []
    assert [member["role"] for member in settings["members"]] == ["admin"]
    projects = app.state.services.projects
    assert projects.git(imported["path"], "log", "--format=%s") == "feat(project): import API"
    assert client.get(f"/api/worktrees/{worktree}").json()["commit"] == source["commit"]


def test_import_reads_a_nested_project_folder_and_ignores_local_files(app, client, worktree):
    files = client.get(f"/api/worktrees/{worktree}").json()["files"]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("api-main/", "")
        for name, content in {
            **files,
            ".git/config": "[core]\n",
            ".env": "PRIVATE_VALUE=not-for-import\n",
            "data/input.csv": "id\n1\n",
            "notes.txt": "Unrelated local file",
            "templates/notes.txt": "Not a template",
        }.items():
            archive.writestr("api-main/" + name, content)
        archive.writestr("__MACOSX/api-main/._flow.json", b"\x00\x05\x16\x07")
    response = import_zip(client, output.getvalue(), "  Imported copy  ")
    assert response.status_code == 200, response.text
    imported = response.json()
    copy = client.get(f"/api/worktrees/{imported['id']}").json()
    assert copy["bundle"]["flow"]["name"] == "Imported copy"
    assert set(copy["files"]) == set(files)
    path = Path(imported["path"])
    projects = app.state.services.projects
    assert set(projects.git(path, "ls-files").splitlines()) == {*files, ".gitignore"}
    for name in (".env", "data", "notes.txt", "templates/notes.txt", "__MACOSX"):
        assert not (path / name).exists()


def test_import_reports_what_the_archive_cannot_carry(app, client, worktree, tmp_path):
    example = client.post("/api/example", json={"name": "Revenue lab"}).json()
    response = import_zip(client, client.get(f"/api/worktrees/{example['id']}/archive.zip").content)
    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == {"connections": ["sample_" + example["project"]], "files": []}

    files = client.get(f"/api/worktrees/{worktree}").json()["files"]
    uploaded = str(tmp_path / "instance" / "resources" / "project_elsewhere" / "orders.csv")

    def source(identity, label, **params):
        return {"id": identity, "template": "load_csv", "label": label, "params": params}

    flow = json.loads(files["flow.json"])
    flow["nodes"] = [
        source("upload", "Uploaded orders", file=uploaded),
        source("remote", "Remote orders", connection="warehouse", file="s3://bucket/orders.csv"),
        {"id": "packaged", "component": "sources", "label": "Packaged sources", "params": {}},
    ]
    component = {"nodes": [source("inner", "Inner", connection="", file=uploaded)], "edges": []}
    data = project_zip(
        {**files, "flow.json": json.dumps(flow), "components/sources.json": json.dumps(component)}
    )
    response = import_zip(client, data)
    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == {
        "connections": ["warehouse"],
        "files": ["Packaged sources", "Uploaded orders"],
    }


@pytest.mark.parametrize(
    "path",
    [
        "/srv/duckpad/resources/project_old/orders.csv",
        "C:\\Duckpad\\resources\\project_old\\orders.csv",
        "D:/exports/orders.csv",
        "\\\\files.example.test\\share\\orders.csv",
    ],
)
def test_import_reports_absolute_files_from_any_operating_system(client, worktree, path):
    files = client.get(f"/api/worktrees/{worktree}").json()["files"]
    flow = json.loads(files["flow.json"])
    flow["nodes"] = [
        {"id": "orders", "template": "load_csv", "label": "Orders", "params": {"file": path}},
        {"id": "relative", "template": "load_csv", "label": "Relative", "params": {"file": "orders.csv"}},
    ]
    response = import_zip(client, project_zip({**files, "flow.json": json.dumps(flow)}))
    assert response.status_code == 200, response.text
    assert response.json()["warnings"]["files"] == ["Orders"]


@pytest.mark.parametrize(
    ("entries", "complete", "error"),
    [
        (None, True, "Choose a readable ZIP archive of a Duckpad project"),
        ({"README.md": "# No flow\n"}, True, "The archive must contain one Duckpad project"),
        (
            {"first/flow.json": "{}", "second/flow.json": "{}"},
            True,
            "The archive must contain one Duckpad project",
        ),
        ({"flow.json": "{"}, False, "flow.json is not valid JSON: Expecting property name"),
        ({"components/report.json": "[]"}, False, "components/report.json must contain a JSON object"),
        ({"templates/broken.sql": b"\xff"}, False, "templates/broken.sql is not valid UTF-8 text"),
    ],
)
def test_invalid_archives_do_not_create_projects(app, client, worktree, entries, complete, error):
    files = {} if complete else client.get(f"/api/worktrees/{worktree}").json()["files"]
    data = b"not a zip" if entries is None else project_zip({**files, **entries})
    before = client.get("/api/workspace").json()["projects"]
    response = import_zip(client, data, "Rejected")
    assert response.status_code == 422, response.text
    assert response.json()["error"].startswith(error)
    assert client.get("/api/workspace").json()["projects"] == before
    assert len(list((app.state.services.store.home / "projects").iterdir())) == len(before)


def test_failed_import_leaves_no_project_folder(app, client, worktree, monkeypatch):
    data = client.get(f"/api/worktrees/{worktree}/archive.zip").content
    projects = app.state.services.projects
    before = set((projects.store.home / "projects").iterdir())

    def fail(path, message):
        raise Problem("Cannot commit the imported project", 500)

    monkeypatch.setattr(projects, "commit", fail)
    response = import_zip(client, data)
    assert response.status_code == 500
    assert response.json()["error"] == "Cannot commit the imported project"
    assert len(client.get("/api/workspace").json()["projects"]) == 1
    assert set((projects.store.home / "projects").iterdir()) == before


def test_import_rejects_duplicate_and_oversized_archives(app, client, worktree, monkeypatch):
    files = client.get(f"/api/worktrees/{worktree}").json()["files"]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("flow.json", files["flow.json"])
    response = import_zip(client, output.getvalue())
    assert response.status_code == 422
    assert response.json()["error"] == "The archive contains flow.json more than once"
    expanded = project_zip({**files, "README.md": "A" * 2_000_000})
    monkeypatch.setattr("duckpad.archive.MAX_PROJECT_BYTES", 1_000_000)
    response = import_zip(client, expanded)
    assert response.status_code == 413
    assert response.json()["error"] == "Extracted project files are limited to 64 MiB"
    monkeypatch.setattr("duckpad.archive.MAX_ARCHIVE_BYTES", len(expanded) - 1)
    response = import_zip(client, expanded)
    assert response.status_code == 413
    assert response.json()["error"] == "Project archives are limited to 16 MiB"
    assert len(client.get("/api/workspace").json()["projects"]) == 1


def test_unexpected_errors_are_logged_and_hidden_from_clients(app, client, monkeypatch, caplog):
    def fail():
        raise RuntimeError("internal detail /srv/secret")

    monkeypatch.setattr(app.state.services.catalog, "public", fail)
    with caplog.at_level(logging.ERROR, logger="duckpad.app"):
        response = client.get("/api/catalog")
    assert response.status_code == 500
    assert response.json() == {"error": "Internal server error", "detail": None}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "Unexpected error in GET /api/catalog" in caplog.text
    assert "RuntimeError: internal detail /srv/secret" in caplog.text


def test_framework_errors_use_the_problem_format(client):
    response = client.delete("/api/workspace")
    assert response.status_code == 405
    assert response.json() == {"error": "Method Not Allowed", "detail": None}
    assert "GET" in response.headers["allow"]


@pytest.mark.parametrize(
    "bundle",
    [
        {},
        {"flow": []},
        {"flow": {}, "templates": []},
        {"flow": {}, "templates": {"source": 1}},
        {"flow": {}, "documentation": {"project": ["README"]}},
        {"flow": {}, "pyproject": {"project": {}}},
    ],
)
def test_malformed_save_bundles_are_rejected_without_changes(client, worktree, bundle):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    response = client.put(
        f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "bundle": bundle}
    )
    assert response.status_code == 422, response.text
    assert client.get(f"/api/worktrees/{worktree}").json()["files"] == snapshot["files"]


def test_saved_flow_names_need_not_be_text(client, worktree):
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    bundle = {**snapshot["bundle"], "flow": {**snapshot["bundle"]["flow"], "name": 7}, "pyproject": None}
    response = client.put(
        f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "bundle": bundle}
    )
    assert response.status_code == 200, response.text
    assert 'name = "duckpad-project-untitled-project"' in response.json()["files"]["pyproject.toml"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/users", {"username": "new"}),
        ("post", "/api/users", {"username": "new", "password": "long-enough-password", "role": "owner"}),
        ("patch", "/api/users/{admin}", {"active": "no"}),
        ("patch", "/api/users/{admin}", {"username": "renamed"}),
        ("post", "/api/password", {"password": "long-enough-password"}),
        ("put", "/api/projects/{project}/members/{admin}", {}),
        ("put", "/api/projects/{project}/members/{admin}", {"role": "owner"}),
    ],
)
def test_malformed_account_and_access_bodies_are_rejected_without_changes(
    app, client, worktree, method, path, body
):
    store = app.state.services.store
    project = store.get("worktree", worktree)["project"]
    users = store.all("user")
    access = app.state.access.record(project)
    admin = store.find_user("admin")["id"]
    response = client.request(method, path.format(project=project, admin=admin), json=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"].startswith("Invalid request: body")
    assert store.all("user") == users
    assert app.state.access.record(project) == access


def test_password_change_checks_the_current_password(app, client):
    current, replacement = app.state.auth.initial_password, "replacement-password"
    wrong = client.post("/api/password", json={"current": "incorrect-password", "password": replacement})
    assert wrong.status_code == 403
    short = client.post("/api/password", json={"current": current, "password": "short"})
    assert short.status_code == 400
    assert client.post("/api/password", json={"current": current, "password": replacement}).status_code == 200
    assert app.state.auth.login("admin", replacement, peer="test")


def upload_folder(app, worktree):
    services = app.state.services
    return services.store.home / "resources" / services.projects.get(worktree)["project"]


def upload_files(app, worktree):
    folder = upload_folder(app, worktree)
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_upload_stores_a_complete_file_under_the_project_resources(app, client, worktree):
    response = client.post(
        f"/api/worktrees/{worktree}/uploads", files={"file": ("nested/orders.csv", b"id\n1\n", "text/csv")}
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert not Path(result["path"]).is_absolute()
    path = upload_folder(app, worktree) / result["path"]
    assert result["name"] == "orders.csv"
    assert path.parent == upload_folder(app, worktree)
    assert path.name.endswith("_orders.csv")
    assert path.read_bytes() == b"id\n1\n"
    assert upload_files(app, worktree) == [path.name]


@pytest.mark.parametrize(
    ("filename", "name"),
    [
        ("C:\\Users\\me\\orders.csv", "orders.csv"),
        ("../../orders.csv", "orders.csv"),
        ("ord\x00ers\x1f.csv", "orders.csv"),
        ("", "data.csv"),
        ("..", ".."),
        ("é" * 150 + ".csv", "é" * 98 + ".csv"),
    ],
)
def test_upload_names_keep_only_a_safe_base_name(filename, name):
    assert upload_name(filename) == name
    assert len(upload_name(filename).encode()) <= 200


def test_uploads_need_a_file(app, client, worktree):
    missing = client.post(f"/api/worktrees/{worktree}/uploads", data={"name": "orders.csv"})
    assert missing.status_code == 422
    assert missing.json()["error"] == "Choose a file to upload"
    assert upload_files(app, worktree) == []


def test_failed_upload_leaves_no_partial_file(app, client, worktree, monkeypatch, caplog):
    def fail(self, target):
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "replace", fail)
    with caplog.at_level(logging.ERROR, logger="duckpad.app"):
        response = client.post(
            f"/api/worktrees/{worktree}/uploads", files={"file": ("orders.csv", b"id\n1\n", "text/csv")}
        )
    assert response.status_code == 500
    assert str(upload_folder(app, worktree)) not in response.text
    assert upload_files(app, worktree) == []


@pytest.mark.parametrize("operation", ["group", "rename", "import"])
def test_structural_edits_reject_stale_revisions_without_writing(app, client, worktree, operation):
    projects = app.state.services.projects
    snapshot = projects.snapshot(worktree)
    changed = {**snapshot["files"], "README.md": "A concurrent edit"}
    current = projects.write(worktree, snapshot["revision"], changed)
    if operation == "group":
        suffix, data = "group", {"nodes": ["missing"], "name": "Group"}
    elif operation == "rename":
        suffix, data = "variables/before/rename", {"name": "after"}
    else:
        suffix, data = "import", {"source_worktree": worktree, "kind": "templates", "id": "missing"}
    response = client.post(
        f"/api/worktrees/{worktree}/{suffix}", json={"revision": snapshot["revision"], **data}
    )
    assert response.status_code == 409, response.text
    after = projects.snapshot(worktree)
    assert after["revision"] == current["revision"]
    assert after["files"] == changed
