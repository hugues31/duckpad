"""Built-in templates come from the release; a project holds only the templates it owns or links."""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from helpers import wait_run

from duckpad import builtin_templates
from duckpad.app import create_app
from duckpad.builtin_templates import BUILTINS, PUBLISHED, link_builtins
from duckpad.projects import BUILTIN_COPIES

# The SQL transform as Duckpad 0.1.0 copied it into new projects.
FIRST_SQL = (
    "-- @label SQL transform\n"
    "-- @description A reusable SQL template with named ports and typed parameters.\n"
    "-- @input source\n"
    "-- @output result\n"
    "SELECT * FROM {{ source }};\n"
)
ROWS = "-- @label Rows\n-- @output result\nSELECT * FROM (VALUES (1, 10), (2, -5)) AS t(id, amount);\n"


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "instance", watch=False)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        yield client


def edge(source, target):
    return {
        "id": f"{source}-{target}",
        "source": source,
        "source_handle": "result",
        "target": target,
        "target_handle": "source",
    }


def test_a_new_project_offers_every_built_in_without_holding_one(client):
    worktree = client.post("/api/projects", json={"name": "Empty"}).json()
    view = client.get(f"/api/worktrees/{worktree['id']}").json()
    assert not [name for name in view["files"] if name.startswith("templates/")]
    assert view["bundle"]["templates"] == {}
    assert list(view["parsed_templates"]) == list(BUILTINS)
    assert {parsed["origin"] for parsed in view["parsed_templates"].values()} == {"built-in"}
    assert view["parsed_templates"]["filter"]["inputs"] == ["source"]
    assert view["builtin_templates"] == BUILTINS


def test_a_project_template_replaces_its_built_in_in_place(client):
    worktree = client.post("/api/projects", json={"name": "Customized"}).json()
    path = f"/api/worktrees/{worktree['id']}"
    snapshot = client.get(path).json()
    files = {
        **snapshot["files"],
        "templates/rows.sql": ROWS,
        "templates/filter.sql": BUILTINS["filter"].replace("-- @label Filter", "-- @label Keep rows"),
    }
    assert client.put(path, json={"revision": snapshot["revision"], "files": files}).status_code == 200
    parsed = client.get(path).json()["parsed_templates"]
    assert list(parsed) == [*BUILTINS, "rows"]
    assert (parsed["filter"]["label"], parsed["filter"]["origin"]) == ("Keep rows", "customized")
    assert (parsed["rows"]["origin"], parsed["join"]["origin"]) == ("custom", "built-in")


def test_linking_a_built_in_writes_its_release_code_in_the_same_save_and_runs(app, client):
    worktree = client.post("/api/projects", json={"name": "Linked"}).json()
    path = f"/api/worktrees/{worktree['id']}"
    snapshot = client.get(path).json()
    bundle = snapshot["bundle"]
    bundle["node_sql"] = {"nodes/rows.sql": ROWS}
    bundle["flow"]["nodes"] = [
        {"id": "rows", "preset": "sql", "params": {}, "position": {"x": 0, "y": 0}},
        {"id": "kept", "template": "sql", "params": {}, "position": {"x": 200, "y": 0}},
    ]
    bundle["flow"]["edges"] = [edge("rows", "kept")]
    saved = client.put(path, json={"revision": snapshot["revision"], "bundle": bundle})
    assert saved.status_code == 200, saved.text
    assert saved.json()["files"]["templates/sql.sql"] == BUILTINS["sql"]
    projects = app.state.services.projects
    changed = projects.git(worktree["path"], "show", "--name-only", "--format=", saved.json()["change"])
    assert set(changed.split()) == {"flow.json", "nodes/rows.sql", "templates/sql.sql"}
    run = client.post(path + "/runs", json={"environment": "dev"})
    assert wait_run(app.state.services.store, run.json())["status"] == "success"
    preview = client.get(path + "/preview/kept", params={"environment": "dev"}).json()
    assert [row["values"] for row in preview["rows"]] == [[1, 10], [2, -5]]

    # The linked node keeps the project's file: a later release cannot change what it runs.
    # An unmodified copy of a released version is linked, not customized.
    view = client.get(path).json()
    assert view["parsed_templates"]["sql"]["origin"] == "linked"
    edited = client.get(path).json()
    edited["bundle"]["templates"]["sql"] = BUILTINS["sql"].replace("SELECT *", "SELECT DISTINCT *")
    saved = client.put(path, json={"revision": edited["revision"], "bundle": edited["bundle"]})
    assert saved.status_code == 200, saved.text
    assert client.get(path).json()["parsed_templates"]["sql"]["origin"] == "customized"


def test_link_builtins_writes_only_what_new_links_miss():
    flow = {"nodes": [{"id": "a", "template": "filter"}], "edges": []}
    linked = {"flow.json": json.dumps(flow)}
    # A link the base already had keeps the deletion of its file, which diagnostics then report.
    assert link_builtins(linked, linked) == linked
    added = link_builtins({}, linked)
    assert added == {**linked, "templates/filter.sql": BUILTINS["filter"]}
    # The project's own version stays, and so do project templates and malformed graphs.
    customized = {**linked, "templates/filter.sql": "-- @output result\nSELECT 1;\n"}
    assert link_builtins({}, customized) == customized
    component = {
        "components/inner.json": json.dumps(
            {"nodes": [{"id": "b", "template": "rows"}, {"id": "c", "template": "join"}]}
        ),
        "flow.json": "{",
    }
    assert link_builtins({}, component) == {**component, "templates/join.sql": BUILTINS["join"]}


def test_imported_archives_get_the_built_ins_their_nodes_link(client):
    import io
    import zipfile

    flow = {"name": "Archive", "nodes": [{"id": "a", "template": "sql", "params": {}}], "edges": []}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("flow.json", json.dumps(flow))
        archive.writestr("documentation.json", "{}")
    response = client.post(
        "/api/projects/import", files={"file": ("archive.zip", output.getvalue(), "application/zip")}
    )
    assert response.status_code == 200, response.text
    files = client.get(f"/api/worktrees/{response.json()['id']}").json()["files"]
    assert files["templates/sql.sql"] == BUILTINS["sql"]


def copies_bundle():
    """A project as earlier releases created it, linking join, with edited and removed built-ins."""
    templates = dict(BUILTINS)
    templates["sql"] = FIRST_SQL
    templates["filter"] = BUILTINS["filter"].replace("-- @label Filter", "-- @label Positive amounts")
    templates["load_oracle"] = "-- @label Load Oracle\n-- @output result\nSELECT 1;\n"
    templates["rows"] = ROWS
    nodes = [{"id": "joined", "template": "join", "params": {}, "position": {"x": 0, "y": 0}}]
    component = {"name": "Inner", "nodes": [{"id": "sorted", "template": "sort", "params": {}}], "edges": []}
    return {
        "flow": {"name": "Old", "nodes": nodes, "edges": []},
        "templates": templates,
        "components": {"inner": component},
        "documentation": {},
    }


def test_a_one_time_cleanup_removes_unchanged_unlinked_copies_on_every_branch(services):
    store, projects, _, _ = services
    main = projects.create("Old", copies_bundle())
    branch = projects.branch(main["id"], "feature")
    job = projects.job_worktree(main["project"], projects.git(main["path"], "rev-parse", "HEAD"))
    head = projects.git(job["path"], "rev-parse", "HEAD")

    projects.remove_builtin_copies()

    kept = {"filter", "join", "sort", "load_oracle", "rows"}
    for worktree in (main, branch):
        snapshot = projects.snapshot(worktree["id"], committed=True)
        assert set(snapshot["bundle"]["templates"]) == kept
        log = projects.git(worktree["path"], "log", "-1", "--format=%s%n%an")
        assert log == "chore(templates): remove unchanged built-in template copies\nDuckpad"
    assert projects.git(job["path"], "rev-parse", "HEAD") == head
    assert store.get("settings", BUILTIN_COPIES)

    # The cleanup runs once: a copy written afterwards, for instance by a linked node, stays.
    snapshot = projects.snapshot(main["id"])
    restored = {**snapshot["files"], "templates/sql.sql": BUILTINS["sql"]}
    projects.write(main["id"], snapshot["revision"], restored)
    projects.remove_builtin_copies()
    assert "templates/sql.sql" in projects.snapshot(main["id"])["files"]


def test_startup_removes_the_copies_before_serving(tmp_path):
    app = create_app(tmp_path / "instance", watch=False)
    worktree = app.state.services.projects.create("Old", copies_bundle())
    with TestClient(app):
        files = app.state.services.projects.snapshot(worktree["id"])["files"]
        assert "templates/load_csv.sql" not in files and "templates/filter.sql" in files


def test_published_versions_cover_the_copies_of_every_release():
    # Only current built-ins can be removed, each with the versions main ever shipped.
    assert builtin_templates.PUBLISHED.keys() == BUILTINS.keys()
    assert hashlib.sha256(FIRST_SQL.encode()).hexdigest() in builtin_templates.PUBLISHED["sql"]
    bundle = copies_bundle()
    assert set(builtin_templates.unchanged_copies(bundle)) == BUILTINS.keys() - {"filter", "join", "sort"}


def test_every_built_in_version_is_registered_for_provenance():
    """A changed built-in needs its new digest in builtin_template_versions.json: copies of it would
    otherwise show as customized, and stop counting as unmodified."""
    missing = [
        identity
        for identity, text in BUILTINS.items()
        if hashlib.sha256(text.encode()).hexdigest() not in PUBLISHED[identity]
    ]
    assert missing == []
