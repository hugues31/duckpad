import copy
import json
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest
from fastapi.testclient import TestClient
from helpers import join_run

from duckpad.app import create_app
from duckpad.bundle import bundle_to_files
from duckpad.comparison import commit_message, compare_files
from duckpad.components import group
from duckpad.git import command
from duckpad.git.command import GitError
from duckpad.git.identity import commit_author
from duckpad.git.remote import validate_url
from duckpad.git.workspace import GitWorkspace, history_cache_key
from duckpad.services import Services
from duckpad.util import Problem


def bundle():
    return {
        "flow": {
            "name": "Revenue",
            "nodes": [
                {
                    "id": "orders",
                    "template": "orders",
                    "label": "Orders",
                    "params": {},
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "filter",
                    "template": "filter",
                    "label": "Paid orders",
                    "params": {"minimum": 0},
                    "position": {"x": 220, "y": 0},
                },
                {
                    "id": "total",
                    "template": "total",
                    "label": "Regional revenue",
                    "params": {},
                    "position": {"x": 440, "y": 0},
                },
            ],
            "edges": [
                {
                    "id": "a",
                    "source": "orders",
                    "source_handle": "result",
                    "target": "filter",
                    "target_handle": "source",
                },
                {
                    "id": "b",
                    "source": "filter",
                    "source_handle": "result",
                    "target": "total",
                    "target_handle": "source",
                },
            ],
        },
        "templates": {
            "orders": "-- @label Orders\n-- @output result\nSELECT 1 AS amount;",
            "filter": "-- @label Filter\n-- @input source\n-- @param minimum: number = 0\n-- @output result\nSELECT * FROM {{ source }} WHERE amount > {{ minimum }};",
            "total": "-- @label Regional revenue\n-- @input source\n-- @output result\nSELECT SUM(amount) AS revenue FROM {{ source }};",
        },
        "components": {},
        "documentation": {},
    }


@pytest.fixture
def project(services):
    _, projects, _, _ = services
    return projects, projects.create("Revenue", bundle())


def edit(projects, worktree, action):
    snapshot = projects.snapshot(worktree["id"])
    action(snapshot["bundle"])
    return projects.write(worktree["id"], snapshot["revision"], bundle_to_files(snapshot["bundle"]))


def last_message(projects, worktree):
    return projects.versioning.history(worktree["id"], limit=1)["items"][0]["message"]


def apply(projects, review, choices=None):
    proposal = projects.versioning.proposal(review["worktree"], review["id"], choices or {})
    return projects.versioning.apply(
        review["worktree"], review["id"], choices or {}, proposal["proposal_revision"]
    )


def test_comparison_freezes_working_files_without_saves_or_execution(project, monkeypatch):
    projects, main = project
    head = projects.git(main["path"], "rev-parse", "HEAD")
    files = projects.read_files(main)
    data = json.loads(files["flow.json"])
    data["nodes"][1]["params"]["minimum"] = 42
    Path(main["path"], "flow.json").write_text(json.dumps(data))
    before_status = projects.git(main["path"], "status", "--porcelain")

    def forbidden(*args, **kwargs):
        raise AssertionError("Comparison tried to mutate or execute")

    monkeypatch.setattr(projects, "flush", forbidden)
    monkeypatch.setattr(projects, "commit", forbidden)
    monkeypatch.setattr(projects, "on_change", forbidden)
    result = projects.versioning.compare(main["id"], "HEAD", "working")
    assert result["a"]["commit"] == head
    assert result["b"]["ref"].startswith("frozen_")
    assert result["impact"]["status"] == "partial"
    assert result["impact"]["direct"] == ["filter"]
    assert result["impact"]["downstream"] == ["total"]
    # Each version is drawn as the canvas draws it: its graph and the ports its code declares.
    for side, minimum in (("before", 0), ("after", 42)):
        view = result["sides"][side]
        assert view["bundle"]["flow"]["nodes"][1]["params"]["minimum"] == minimum
        assert set(view["parsed_templates"]) == {"orders", "filter", "total"}
        assert view["parsed_templates"]["filter"]["outputs"] == ["result"]
    Path(main["path"], "flow.json").write_text(files["flow.json"])
    frozen = projects.versioning.compare(main["id"], result["a"]["ref"], result["b"]["ref"])
    assert frozen["entities"] == result["entities"]
    assert frozen["b"] == result["b"]
    assert frozen["a"]["commit"] == result["a"]["commit"]
    assert projects.git(main["path"], "rev-parse", "HEAD") == head
    assert before_status and not projects.git(main["path"], "status", "--porcelain")
    assert projects.store.all("run") == []


def test_layout_names_sql_and_parameters_have_distinct_categories():
    before = bundle()
    after = copy.deepcopy(before)
    after["flow"]["nodes"][1]["position"] = {"x": 800, "y": 800}
    report = compare_files(bundle_to_files(before), bundle_to_files(after))
    assert report["categories"] == {"processing": 0, "documentation": 0, "layout": 1}
    assert report["impact"]["direct"] == report["impact"]["downstream"] == []
    assert report["impact"]["status"] == "not_applicable"
    assert commit_message(bundle_to_files(before), bundle_to_files(after)).startswith(
        "style(canvas): reposition Paid orders"
    )
    after["flow"]["nodes"][1]["params"]["label"] = "sensitive-parameter-value"
    after["flow"]["nodes"][1]["label"] = "Renamed filter"
    report = compare_files(bundle_to_files(before), bundle_to_files(after))
    node = next(e for e in report["entities"] if e["id"] == "node/filter")
    assert set(node["categories"]) == {"processing", "layout", "documentation"}
    assert "sensitive-parameter-value" not in commit_message(bundle_to_files(before), bundle_to_files(after))
    after = copy.deepcopy(before)
    after["templates"]["total"] = after["templates"]["total"].replace("Regional revenue", "Regional sales")
    report = compare_files(bundle_to_files(before), bundle_to_files(after))
    assert report["categories"]["processing"] == 0
    assert not report["impact"]["direct"]
    after["templates"]["total"] += "\n-- SQL implementation change"
    entity = next(
        e
        for e in compare_files(bundle_to_files(before), bundle_to_files(after))["entities"]
        if e["id"] == "template/total"
    )
    assert set(entity["categories"]) == {"processing", "documentation"}


def test_deleted_nodes_and_edges_and_nested_scopes_remain_inspectable():
    before = bundle()
    after = copy.deepcopy(before)
    after["flow"]["nodes"].pop()
    after["flow"]["edges"].pop()
    report = compare_files(bundle_to_files(before), bundle_to_files(after))
    removed = [e for e in report["entities"] if e["status"] == "removed"]
    assert {e["id"] for e in removed} == {"node/total", "edge/b"}
    assert all(e["before"] and e["after"] is None for e in removed)
    nested, instance = group(before, ["filter", "total"], "Summary")
    outer, outer_instance = group(nested, [instance], "Nested report")
    changed = copy.deepcopy(outer)
    changed["templates"]["filter"] += "\n-- changed SQL"
    result = compare_files(bundle_to_files(outer), bundle_to_files(changed))
    assert f"{outer_instance}::{instance}::filter" in result["impact"]["direct"]
    assert f"{outer_instance}::{instance}::total" in result["impact"]["downstream"]
    assert outer_instance in result["impact"]["after_scopes"]
    changed["templates"]["filter"] = "not a valid definition"
    partial = compare_files(bundle_to_files(outer), bundle_to_files(changed))
    assert partial["impact"]["status"] == "partial"
    assert partial["impact"]["diagnostics"]


def test_commit_summaries_external_batches_multiple_entities_and_noop(project):
    projects, main = project
    first = projects.git(main["path"], "rev-parse", "HEAD")
    renamed = edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="Qualifying orders"))
    assert last_message(projects, main) == "docs(node): rename Qualifying orders"
    edit(projects, main, lambda b: None)
    assert projects.snapshot(main["id"])["commit"] == renamed["commit"]
    snapshot = projects.snapshot(main["id"])
    snapshot["bundle"]["flow"]["nodes"][1]["params"]["minimum"] = 10
    snapshot["bundle"]["templates"]["total"] += "\n-- change"
    for name, content in bundle_to_files(snapshot["bundle"]).items():
        Path(main["path"], name).write_text(content)
    projects.flush(main["id"])
    message = projects.git(main["path"], "log", "-1", "--format=%B")
    assert message.startswith("feat(project): update 2 elements")
    assert "[external]" in message and "Qualifying orders" in message and "Regional revenue" in message
    assert projects.git(main["path"], "cat-file", "-t", first) == "commit"
    Path(main["path"], "private.txt").write_text("never publish")
    projects.git(main["path"], "add", "private.txt")
    edit(projects, main, lambda b: b["documentation"].update(project="Description"))
    assert "private.txt" not in projects.git(main["path"], "ls-tree", "-r", "--name-only", "HEAD")
    assert "private.txt" in projects.git(main["path"], "diff", "--cached", "--name-only")


def test_review_field_choices_keeps_ancestry_and_rejects_stale_heads(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, main, lambda b: b["flow"]["nodes"][1]["params"].update(minimum=10))
    edit(projects, feature, lambda b: b["flow"]["nodes"][1]["params"].update(minimum=20))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    conflict = review["conflicts"][0]
    assert conflict["path"] == "flow.json/nodes/filter/params/minimum"
    assert [conflict[k]["value"] for k in ("base", "current", "incoming")] == [0, 10, 20]
    with pytest.raises(Problem, match="Resolve conflicts"):
        apply(projects, review)
    choices = {conflict["path"]: "incoming"}
    result = apply(projects, review, choices)
    assert result["bundle"]["flow"]["nodes"][1]["params"]["minimum"] == 20
    assert projects.git(main["path"], "show", "-s", "--format=%P", "HEAD").split() == [
        review["target_head"],
        review["source_head"],
    ]
    assert last_message(projects, main) == "chore(merge): merge feature into main"
    # Same files, different ancestry still invalidates the reviewed target.
    edit(projects, feature, lambda b: b["documentation"].update(project="New documentation"))
    stale = projects.versioning.prepare(main["id"], "refs/heads/feature")
    projects.git(main["path"], "commit", "--allow-empty", "-m", "chore: advance ancestry")
    with pytest.raises(Problem, match="heads changed"):
        apply(projects, stale)
    assert not projects.snapshot(main["id"])["bundle"]["documentation"]


def test_dirty_source_destination_and_invalid_combination_are_rejected(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Ready"))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    Path(feature["path"], "README.md").write_text("Still editing")
    with pytest.raises(Problem, match="Pending external"):
        apply(projects, review)
    assert projects.git(main["path"], "rev-parse", "HEAD") == review["target_head"]
    projects.flush(feature["id"])

    def remove_total(b):
        b["flow"]["nodes"].pop()
        b["flow"]["edges"].pop()

    def add_dependent(b):
        b["flow"]["nodes"].append({"id": "copy", "template": "filter", "params": {}})
        b["flow"]["edges"].append(
            {
                "id": "c",
                "source": "total",
                "source_handle": "result",
                "target": "copy",
                "target_handle": "source",
            }
        )

    edit(projects, main, remove_total)
    edit(projects, feature, add_dependent)
    invalid = projects.versioning.prepare(main["id"], "refs/heads/feature")
    assert invalid["diagnostics"]
    with pytest.raises(Problem, match="validation errors"):
        apply(projects, invalid)


def test_history_pagination_real_merge_parents_and_element_filter(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Incoming"))
    edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="Paid"))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    merged = apply(projects, review)
    record = projects.versioning.history(main["id"], limit=1)
    assert record["items"][0]["parents"] == [review["target_head"], review["source_head"]]
    for index in range(101):
        projects.git(main["path"], "commit", "--allow-empty", "-m", f"chore: checkpoint {index}")
    first = projects.versioning.history(main["id"], limit=100)
    second = projects.versioning.history(main["id"], ref=first["head"], offset=first["next"], limit=100)
    assert len(first["items"]) == 100 and len(second["items"]) == 5
    assert not {c["commit"] for c in first["items"]} & {c["commit"] for c in second["items"]}
    node_history = projects.versioning.history(main["id"], ref=merged["commit"], entity="node/filter")
    assert any(c["commit"] == review["target_head"] for c in node_history["items"])


def test_element_summary_credits_the_commits_that_changed_the_element(project):
    projects, main = project
    people = {
        name: {"name": name, "email": f"{name.lower()}@example.invalid"} for name in ("Ada", "Bob", "Cy")
    }
    summary = projects.versioning.element_summary
    initial = summary(main["id"], "node/filter")
    assert initial["exists"] and initial["changes"] == 1 and initial["complete"]
    assert initial["created"]["status"] == "added" and initial["created"] == initial["last"]
    with commit_author(people["Ada"]):
        edit(projects, main, lambda b: b["flow"]["nodes"][1]["params"].update(minimum=5))
    with commit_author(people["Bob"]):
        edit(projects, main, lambda b: b["flow"]["nodes"][2]["position"].update(x=500))
        feature = projects.branch(main["id"], "feature")
        edit(projects, feature, lambda b: b["flow"]["nodes"][1]["position"].update(y=80))
        edited = projects.git(feature["path"], "rev-parse", "HEAD")
    with commit_author(people["Cy"]):
        edit(projects, main, lambda b: b["documentation"].update(project="Main notes"))
        merged = apply(projects, projects.versioning.prepare(main["id"], "refs/heads/feature"))
    assert projects.git(main["path"], "rev-parse", "HEAD") == merged["commit"]
    result = summary(main["id"], "node/filter")
    # The merge only brings Bob's edit, so Bob keeps the credit.
    assert result["last"]["commit"] == edited
    assert result["last"]["author"] == "Bob" and result["last"]["status"] == "modified"
    assert result["last"]["categories"] == ["layout"]
    assert result["created"] == initial["created"]
    assert result["authors"] == ["Bob", "Ada", initial["created"]["author"]]
    # The count matches the element history, which also lists the merge.
    history = projects.versioning.history(main["id"], entity="node/filter")["items"]
    assert result["changes"] == len(history) == 4 and history[0]["commit"] == merged["commit"]
    assert summary(main["id"], "node/total")["last"]["author"] == "Bob"
    before = summary(main["id"], "node/filter", ref=f"{edited}~1")
    assert before["last"]["author"] == "Ada" and before["last"]["categories"] == ["processing"]
    with commit_author(people["Cy"]):

        def add_node(b):
            b["flow"]["nodes"].append({"id": "custom", "params": {}, "position": {"x": 0, "y": 200}})
            b["node_sql"] = {"nodes/custom.sql": "-- @output result\nSELECT 1 AS value;"}

        edit(projects, main, add_node)
    with commit_author(people["Ada"]):
        edit(
            projects,
            main,
            lambda b: b["node_sql"].update({"nodes/custom.sql": "-- @output result\nSELECT 2;"}),
        )
        edit(projects, main, lambda b: b["templates"].update(filter=b["templates"]["filter"] + "\n"))
    custom = summary(main["id"], "node/custom")
    assert custom["created"]["author"] == "Cy" and custom["last"]["author"] == "Ada"
    assert custom["last"]["categories"] == ["processing"] and custom["changes"] == 2
    # Editing a linked node's template changes the template, not the node.
    assert summary(main["id"], "node/filter")["last"]["commit"] == edited
    template = summary(main["id"], "template/filter")
    assert template["last"]["author"] == "Ada" and template["changes"] == 2
    removed = summary(main["id"], "node/missing")
    assert not removed["exists"] and removed["last"] is None and removed["changes"] == 0
    for entity in ("flow", "edge/a", "node/", "component/../node/a", "template/../flow"):
        with pytest.raises(Problem, match="Choose a node or template"):
            summary(main["id"], entity)


def test_element_history_parses_each_graph_once_within_a_bounded_window(project, monkeypatch):
    from duckpad.git import workspace as module

    projects, main = project
    workspace = projects.versioning
    for x in range(1, 5):
        edit(projects, main, lambda b, x=x: b["flow"]["nodes"][0]["position"].update(x=x))
    parse, parsed = module.graph_node, []
    monkeypatch.setattr(
        module, "graph_node", lambda content, node: parsed.append(node) or parse(content, node)
    )
    summary = workspace.element_summary(main["id"], "node/orders")
    assert summary["changes"] == 5 and summary["complete"]
    graphs = len(parsed)
    assert graphs == 5
    # Graph blobs never change: later requests, from any viewer, parse only new ones.
    assert len(workspace.history(main["id"], entity="node/orders")["items"]) == 5
    assert workspace.element_summary(main["id"], "node/orders") == summary
    assert len(parsed) == graphs
    edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="Paid"))
    assert workspace.element_summary(main["id"], "node/orders")["changes"] == 5
    assert len(parsed) == graphs + 1
    # Like the summary, element history reads only the latest commits; the cache stays bounded.
    monkeypatch.setattr(module, "MAX_HISTORY", 3)
    monkeypatch.setattr(module, "MAX_PARSED_NODES", 4)
    edit(projects, main, lambda b: b["flow"]["nodes"][0]["position"].update(x=9))
    history = workspace.history(main["id"], entity="node/orders")
    assert len(history["items"]) == 2 and history["next"] is None and not history["complete"]
    assert len(workspace.parsed_nodes) == 4


def integrated_feature(projects, main):
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Ready"))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    apply(projects, review)
    return feature, review["source_head"]


@pytest.mark.parametrize("state", ["unmerged", "pending", "tracked", "untracked", "locked"])
def test_cleanup_availability_matches_removal_protections(project, state):
    projects, main = project
    feature, reviewed = integrated_feature(projects, main)
    if state == "unmerged":
        edit(projects, feature, lambda b: b["documentation"].update(project="New work"))
    elif state == "pending":
        projects.pending[feature["id"]] = 0
    elif state == "tracked":
        Path(feature["path"], "flow.json").write_text("{}")
    elif state == "untracked":
        Path(feature["path"], "notes.txt").write_text("Keep this file")
    else:
        projects.git(main["path"], "worktree", "lock", feature["path"])
    branches = projects.versioning.branches(main["id"], main["id"])
    row = next(b for b in branches if b["name"] == "feature")
    assert row["cleanup_error"]
    # The Branches tab removes the head it lists.
    with pytest.raises(Problem) as rejected:
        projects.versioning.cleanup(main["id"], feature["id"], main["id"], row["head"])
    assert str(rejected.value) == row["cleanup_error"]
    if state == "unmerged":
        # The post-merge action removes the reviewed head, never commits added since.
        with pytest.raises(Problem, match="branch changed"):
            projects.versioning.cleanup(main["id"], feature["id"], main["id"], reviewed)
    assert Path(feature["path"]).exists() and projects.store.get("worktree", feature["id"])


def test_cleanup_availability_and_destination_context(project):
    projects, main = project
    target = projects.branch(main["id"], "release")
    feature, head = integrated_feature(projects, target)
    branches = {b["name"]: b for b in projects.versioning.branches(main["id"], target["id"])}
    assert branches["feature"]["cleanup_error"] is None
    assert "protected" in branches["main"]["cleanup_error"]
    assert "protected" in branches["release"]["cleanup_error"]
    current = projects.versioning.branches(feature["id"], target["id"])
    assert "protected" in next(b for b in current if b["name"] == "feature")["cleanup_error"]
    # The post-merge action leaves the source and calls cleanup from the destination.
    projects.git(main["path"], "update-ref", "refs/remotes/origin/feature", head)
    projects.versioning.cleanup(target["id"], feature["id"], target["id"], head)
    assert not Path(feature["path"]).exists()
    assert projects.store.get("worktree", feature["id"]) is None
    assert projects.git(main["path"], "rev-parse", "refs/remotes/origin/feature") == head
    assert not any(b["name"] == "feature" for b in projects.versioning.branches(target["id"]))
    # A closed local branch can be opened and removed through the same protected endpoint.
    projects.git(main["path"], "branch", "closed", head)
    closed = next(b for b in projects.versioning.branches(main["id"], target["id"]) if b["name"] == "closed")
    assert closed["worktree"] is None and closed["cleanup_error"] is None
    reopened = projects.versioning.open_branch(main["id"], "closed")
    projects.versioning.cleanup(main["id"], reopened["id"], target["id"], closed["head"])
    other = projects.create("Other", bundle())
    with pytest.raises(Problem, match="from this project"):
        projects.versioning.branches(main["id"], other["id"])


def test_cleanup_survives_a_failed_branch_deletion_and_a_restart(tmp_path, monkeypatch):
    home = tmp_path / "instance"
    services = Services.open(home, isolated=False, enforce_access=False)
    projects = services.projects
    main = projects.create("Revenue", bundle())
    feature, head = integrated_feature(projects, main)
    exports = projects.store.home / "exports" / feature["id"]
    (exports / "dev").mkdir(parents=True)
    (exports / "dev" / "report.csv").write_text("revenue\n1\n")
    run = command.run

    def refuse_ref_deletion(path, *args, **options):
        if args[:2] == ("update-ref", "-d"):
            raise GitError()
        return run(path, *args, **options)

    monkeypatch.setattr(command, "run", refuse_ref_deletion)
    assert projects.versioning.cleanup(main["id"], feature["id"], main["id"], head) == {"ok": True}
    monkeypatch.setattr(command, "run", run)
    assert projects.store.get("worktree", feature["id"]) is None
    assert not Path(feature["path"]).exists() and not exports.exists()
    services.close()
    app = create_app(home)
    with TestClient(app):
        restarted = app.state.services.projects
        assert main["id"] in restarted.observed
        # The branch Git kept is only listed as closed, and opens again.
        branches = restarted.versioning.branches(main["id"])
        assert next(b for b in branches if b["name"] == "feature")["state"] == "closed"
        reopened = restarted.versioning.open_branch(main["id"], "feature")
        assert restarted.git(reopened["path"], "rev-parse", "HEAD") == head


def test_restart_finishes_interrupted_cleanups_and_ignores_lost_directories(tmp_path, monkeypatch):
    home = tmp_path / "instance"
    services = Services.open(home, isolated=False, enforce_access=False)
    projects = services.projects
    main = projects.create("Revenue", bundle())
    feature, head = integrated_feature(projects, main)
    lost = projects.branch(main["id"], "lost")
    # The process stops once the record is deleted, before any file is removed.
    monkeypatch.setattr(projects, "discard", Mock(side_effect=SystemExit))
    with pytest.raises(SystemExit):
        projects.versioning.cleanup(main["id"], feature["id"], main["id"], head)
    assert projects.store.get("worktree", feature["id"]) is None and Path(feature["path"]).exists()
    # A directory deleted outside Duckpad leaves a record without its directory.
    shutil.rmtree(lost["path"])
    services.close()
    app = create_app(home)
    with TestClient(app):
        restarted = app.state.services.projects
        assert lost["id"] not in restarted.observed and main["id"] in restarted.observed
        assert not Path(feature["path"]).exists()
        assert restarted.versioning.open_branch(main["id"], "feature")["branch"] == "feature"


def test_a_worktree_that_cannot_be_recorded_leaves_no_checkout(project, monkeypatch):
    projects, main = project
    put = projects.store.put

    def refuse_worktree(kind, key, value):
        if kind == "worktree":
            raise RuntimeError("Simulated write failure")
        return put(kind, key, value)

    projects.git(main["path"], "branch", "existing")
    monkeypatch.setattr(projects.store, "put", refuse_worktree)
    with pytest.raises(RuntimeError, match="Simulated"):
        projects.branch(main["id"], "created")
    with pytest.raises(RuntimeError, match="Simulated"):
        projects.versioning.open_branch(main["id"], "existing")
    monkeypatch.setattr(projects.store, "put", put)
    assert not list((projects.store.home / "worktrees").iterdir())
    # The branch created for the worktree is removed; the branch that already existed is kept.
    assert projects.git(main["path"], "branch", "--list", "created", "existing") == "existing"
    assert projects.branch(main["id"], "created")["branch"] == "created"
    assert projects.versioning.open_branch(main["id"], "existing")["branch"] == "existing"


@pytest.mark.parametrize("execute", [False, True])
def test_cleanup_releases_engine_contexts_and_catalog_remains_writable(tmp_path, execute):
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        services = app.state.services
        projects, engine = services.projects, services.engine
        main = client.post("/api/projects", json={"name": "Cleanup"}).json()
        edit(projects, main, lambda b: b.update(bundle()))
        feature = projects.branch(main["id"], "feature")
        for environment in ("dev", "prod"):
            response = client.get(f"/api/worktrees/{feature['id']}/status?environment={environment}")
            assert response.status_code == 200
        if execute:
            run = engine.launch(feature["id"], "dev")
            assert join_run(services.store, run["id"])["status"] == "success"
        contexts = [context for context in engine.pool.contexts.values() if context.worktree == feature["id"]]
        database = engine.context(feature["id"], "dev").db
        retained = engine.context(main["id"], "dev")
        edit(projects, feature, lambda b: b["documentation"].update(project="Ready"))
        review = projects.versioning.prepare(main["id"], "refs/heads/feature")
        apply(projects, review)
        cleanup = {
            "remove_worktree": feature["id"],
            "integrated_worktree": main["id"],
            "expected_head": review["source_head"],
        }
        # A rejected cleanup must preserve its contexts and any running SQL worker.
        response = client.post(
            f"/api/worktrees/{main['id']}/git/cleanup", json={**cleanup, "expected_head": "outdated"}
        )
        assert response.status_code == 409
        assert all(engine.pool.contexts[(c.worktree, c.environment)] is c for c in contexts)
        if database:
            assert database.process.poll() is None
            canceled = threading.Event()
            cursor = Mock(wraps=database.cursor())
            engine.context(feature["id"], "dev").lineage["pending"] = {
                "nodes": {"total"},
                "canceled": canceled,
                "cursor": cursor,
            }

        def cleanup_error():
            response = client.get(
                f"/api/worktrees/{main['id']}/git/branches",
                params={"integrated_worktree": main["id"]},
            )
            assert response.status_code == 200
            return next(b for b in response.json() if b["name"] == "feature")["cleanup_error"]

        assert cleanup_error() is None
        engine.active[feature["id"]] = {"id": "pending"}
        try:
            assert "execution" in cleanup_error()
            response = client.post(f"/api/worktrees/{main['id']}/git/cleanup", json=cleanup)
            assert response.status_code == 409
            assert all(engine.pool.contexts[(c.worktree, c.environment)] is c for c in contexts)
        finally:
            engine.active.pop(feature["id"])
        response = client.post(f"/api/worktrees/{main['id']}/git/cleanup", json=cleanup)
        assert response.status_code == 200, response.text
        assert not any(c.worktree == feature["id"] for c in engine.pool.contexts.values())
        assert engine.context(main["id"], "dev") is retained
        if database:
            assert canceled.is_set()
            cursor.interrupt.assert_called_once_with()
            assert database.closed
            assert database.process.poll() is not None
        assert client.get(f"/api/worktrees/{feature['id']}/status?environment=dev").status_code == 404
        response = client.put(
            "/api/catalog/connector",
            json={"id": "cleanup_test", "name": "Cleanup test", "family": "database", "init_sql": ""},
        )
        assert response.status_code == 200, response.text
        assert services.store.get("connector", "cleanup_test")["name"] == "Cleanup test"
        assert client.delete("/api/catalog/connector/cleanup_test").status_code == 200
        assert services.store.get("connector", "cleanup_test") is None


@pytest.mark.parametrize("operation", ["save", "delete"])
def test_catalog_invalidation_discards_orphaned_worktree_contexts(project, services, operation):
    projects, main = project
    store, _, catalog, engine = services
    connector = {"id": "cleanup_test", "name": "Cleanup test", "family": "database", "init_sql": ""}
    catalog.save("connector", connector)
    feature = projects.branch(main["id"], "feature")
    engine.statuses(feature["id"], "dev")
    context = engine.context(feature["id"], "dev")
    edit(projects, feature, lambda b: b["documentation"].update(project="Ready"))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    apply(projects, review)
    # Bypass the HTTP cleanup hook to exercise defensive invalidation of an orphan.
    projects.versioning.cleanup(main["id"], feature["id"], main["id"], review["source_head"])
    engine.reset_catalog()
    if operation == "save":
        catalog.save("connector", {**connector, "name": "Updated"})
        assert store.get("connector", "cleanup_test")["name"] == "Updated"
    else:
        catalog.delete("connector", "cleanup_test")
        assert store.get("connector", "cleanup_test") is None
    assert not any(c.worktree == feature["id"] for c in engine.pool.contexts.values())
    with pytest.raises(duckdb.ConnectionException, match="closed"):
        context.db.execute("SELECT 1")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@example.com/repo.git",
        "https://token@example.com/repo.git",
        "https://example.com/repo?token=secret",
        "ssh://git:secret@example.com/repo",
        "file:///tmp/repo",
        "ext::command",
        "-oops",
        "git@example.com:repo;evil",
        "https://example.com/repo#token",
    ],
)
def test_remote_urls_reject_credentials_and_unsafe_transports(url):
    with pytest.raises(Problem, match="credential-free") as caught:
        validate_url(url)
    assert url not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/team/repo.git",
        "ssh://git@example.com:2222/team/repo.git",
        "git@example.com:team/repo.git",
    ],
)
def test_remote_urls_allow_https_and_ssh(url):
    assert validate_url(url) == url


@pytest.fixture
def local_remote(project, tmp_path, monkeypatch):
    projects, main = project
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    url = "https://example.invalid/project.git"
    projects.remotes.credentials.save_hosts("", ["https://example.invalid/"])

    def network(path, *args, key=None):
        assert key is None
        argv = [str(remote) if arg == url else arg for arg in args]
        result = subprocess.run(["git", "-C", str(path), *argv], capture_output=True, text=True, timeout=10)
        if result.returncode:
            raise Problem("Remote changed or rejected the push; fetch again", 409)
        return result.stdout.strip()

    monkeypatch.setattr(projects.remotes, "network", network)
    status = projects.remotes.status(main["id"])
    status = projects.remotes.configure(main["id"], url, "main", status["config_revision"])
    return projects, main, remote, status


def push(projects, main, state, **kwargs):
    return projects.remotes.push(
        main["id"], state["config_revision"], state["local_head"], state["remote_head"], **kwargs
    )


def test_fetch_first_publication_incoming_pull_and_push(local_remote):
    projects, main, remote, state = local_remote
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert state["state"] == "new_remote_branch"
    state = push(projects, main, state)
    assert state["state"] == "up_to_date"
    incoming = projects.branch(main["id"], "incoming")
    edit(projects, incoming, lambda b: b["documentation"].update(project="Remote documentation"))
    projects.git(incoming["path"], "push", str(remote), "HEAD:main")
    old_files = projects.read_files(main)
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert state["state"] == "behind" and state["behind"] == 1
    assert projects.read_files(main) == old_files
    review = projects.remotes.pull(
        main["id"], state["config_revision"], state["local_head"], state["remote_head"]
    )
    apply(projects, review)
    remote_before_push = projects.git(remote, "rev-parse", "main")
    assert remote_before_push == review["source_head"]
    state = push(projects, main, projects.remotes.status(main["id"]))
    assert state["state"] == "up_to_date"
    assert projects.git(remote, "rev-parse", "main") != remote_before_push
    assert projects.snapshot(main["id"])["bundle"]["documentation"]["project"] == "Remote documentation"


def edit_ignore_file(projects, worktree, lines):
    """Append lines to .gitignore outside Duckpad, then let Duckpad commit the external edit."""
    ignore = Path(worktree["path"], ".gitignore")
    ignore.write_text(ignore.read_text() + lines)
    projects.flush(worktree["id"])
    return ignore.read_text()


def test_pull_reviews_and_keeps_an_incoming_gitignore_edit(local_remote):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    collaborator = projects.branch(main["id"], "collaborator")
    expected = edit_ignore_file(projects, collaborator, "scratch/\n")
    projects.git(collaborator["path"], "push", str(remote), "HEAD:main")
    edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="Local"))
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    review = projects.remotes.pull(
        main["id"], state["config_revision"], state["local_head"], state["remote_head"]
    )
    change = next(e for e in review["comparison"]["entities"] if e["id"] == "file/.gitignore")
    assert change["status"] == "modified" and change["after"] == expected
    apply(projects, review)
    assert Path(main["path"], ".gitignore").read_text() == expected
    assert projects.read_files(main) == projects.observed[main["id"]]
    push(projects, main, projects.remotes.status(main["id"]))
    # The merge pushed to origin keeps the collaborator's edit instead of reverting it.
    assert projects.git(remote, "show", "main:.gitignore") == expected.strip()


def test_conflicting_gitignore_edits_are_resolved_in_the_review(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    incoming = edit_ignore_file(projects, feature, "scratch/\n")
    edit_ignore_file(projects, main, "cache/\n")
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    assert review["unresolved"] == [".gitignore"]
    apply(projects, review, {".gitignore": "incoming"})
    assert Path(main["path"], ".gitignore").read_text() == incoming


def test_saves_continue_after_a_merge_deletes_gitignore(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    Path(feature["path"], ".gitignore").unlink()
    projects.flush(feature["id"])
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    apply(projects, review)
    assert not Path(main["path"], ".gitignore").exists()

    edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="After the merge"))
    assert ".gitignore" not in projects.git(main["path"], "ls-files").splitlines()
    assert not projects.git(main["path"], "status", "--porcelain")


def test_saves_add_project_files_that_gitignore_matches(project):
    projects, main = project
    edit_ignore_file(projects, main, "nodes/\n")

    def add_node(b):
        b["flow"]["nodes"].append({"id": "custom", "params": {}, "position": {"x": 0, "y": 200}})
        b["node_sql"] = {"nodes/custom.sql": "-- @output result\nSELECT 1 AS value;"}

    edit(projects, main, add_node)
    assert "nodes/custom.sql" in projects.git(main["path"], "ls-files").splitlines()
    assert not projects.git(main["path"], "status", "--porcelain")


def test_remote_divergence_race_dirty_state_and_configuration_changes(local_remote, monkeypatch):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    other = projects.branch(main["id"], "other")
    edit(projects, other, lambda b: b["documentation"].update(project="Other"))
    edit(projects, main, lambda b: b["flow"]["nodes"][1].update(label="Local"))
    projects.git(other["path"], "push", str(remote), "HEAD:main")
    with pytest.raises(Problem, match="Remote head changed"):
        push(projects, main, projects.remotes.status(main["id"]))
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert state["state"] == "diverged" and state["ahead"] == state["behind"] == 1
    with pytest.raises(Problem, match="requires integration"):
        push(projects, main, state)
    review = projects.remotes.pull(
        main["id"], state["config_revision"], state["local_head"], state["remote_head"]
    )
    updated = projects.remotes.configure(main["id"], state["url"], "renamed", state["config_revision"])
    with pytest.raises(Problem, match="configuration"):
        apply(projects, review)
    with pytest.raises(Problem, match="configuration"):
        push(projects, main, state)
    state = projects.remotes.configure(main["id"], state["url"], "main", updated["config_revision"])
    apply(
        projects,
        projects.remotes.pull(
            main["id"], state["config_revision"], state["local_head"], state["remote_head"]
        ),
    )
    state = projects.remotes.status(main["id"])
    network = projects.remotes.network

    # Advance between ls-remote and receive-pack: the exact-head lease must reject it.
    def race(path, *args, key=None):
        if args[0] == "push":
            edit(projects, other, lambda b: b["documentation"].update(project="Concurrent remote"))
            projects.git(other["path"], "push", str(remote), "HEAD:main")
        return network(path, *args, key=key)

    monkeypatch.setattr(projects.remotes, "network", race)
    with pytest.raises(Problem, match="rejected"):
        push(projects, main, state)
    assert projects.git(remote, "rev-parse", "main") == projects.git(other["path"], "rev-parse", "HEAD")
    Path(main["path"], "README.md").write_text("Unsaved")
    with pytest.raises(Problem, match="Pending external"):
        push(projects, main, state)


def test_remote_deletion_recreation_invalid_imports_and_unrelated_history(local_remote):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    projects.git(remote, "update-ref", "-d", "refs/heads/main")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert state["state"] == "remote_deleted"
    with pytest.raises(Problem, match="deleted"):
        push(projects, main, state)
    state = push(projects, main, state, recreate=True)
    other = projects.branch(main["id"], "invalid")
    Path(other["path"], "flow.json").write_text("{")
    projects.flush(other["id"])
    projects.git(other["path"], "push", str(remote), "HEAD:main")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    with pytest.raises(Problem, match="Fix incoming project definitions") as rejected:
        projects.remotes.pull(main["id"], state["config_revision"], state["local_head"], state["remote_head"])
    assert rejected.value.status == 422 and rejected.value.detail[0]["file"] == "flow.json"
    assert projects.snapshot(main["id"])["bundle"] is not None
    unrelated = projects.create("Unrelated", bundle())
    projects.git(unrelated["path"], "push", str(remote), "HEAD:unrelated")
    state = projects.remotes.configure(main["id"], state["url"], "unrelated", state["config_revision"])
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert state["state"] == "unrelated"
    with pytest.raises(Problem, match="Unrelated"):
        projects.remotes.pull(main["id"], state["config_revision"], state["local_head"], state["remote_head"])


def test_unsupported_files_in_ancestry_are_never_synchronized(local_remote):
    projects, main, _, state = local_remote
    Path(main["path"], "secret.txt").write_text("private")
    projects.git(main["path"], "add", "secret.txt")
    projects.git(main["path"], "commit", "-m", "chore: accidental file")
    projects.git(main["path"], "rm", "secret.txt")
    projects.git(main["path"], "commit", "-m", "chore: remove accidental file")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    # Repeat to ensure a failed history validation cannot poison the safe-head cache.
    for _ in range(2):
        with pytest.raises(Problem, match="unsupported files"):
            push(projects, main, state)


def test_rejected_history_is_never_walked_under_the_repository_lock(local_remote, monkeypatch):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    incoming = projects.branch(main["id"], "incoming")
    Path(incoming["path"], "secret.txt").write_text("private")
    projects.git(incoming["path"], "add", "secret.txt")
    projects.git(incoming["path"], "commit", "-m", "chore: accidental file")
    projects.git(incoming["path"], "rm", "secret.txt")
    projects.git(incoming["path"], "commit", "-m", "chore: remove accidental file")
    projects.git(incoming["path"], "push", str(remote), "HEAD:main")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    lock, records, walks = projects.repository(main["project"]), command.records, []

    def record(path, *args, **options):
        if args[0] == "log" and "--raw" in args:
            # A walk under the lock would stall saves and statuses of every worktree of the project.
            walks.append(lock._is_owned())
        return records(path, *args, **options)

    monkeypatch.setattr(command, "records", record)
    for _ in range(2):
        with pytest.raises(Problem, match="unsupported files"):
            projects.remotes.pull(
                main["id"], state["config_revision"], state["local_head"], state["remote_head"]
            )
    assert walks and not any(walks)
    walks.clear()
    # A descendant is rejected in a single walk, before taking the repository lock.
    edit(projects, incoming, lambda b: b["documentation"].update(project="Descendant"))
    with pytest.raises(Problem, match="unsupported files"):
        projects.versioning.prepare(main["id"], "refs/heads/incoming")
    assert walks == [False]


def test_large_history_validation_is_incremental_and_survives_restart(local_remote, monkeypatch):
    projects, main, _, state = local_remote

    def append(count):
        parent = projects.git(main["path"], "rev-parse", "HEAD")
        commits = []
        for index in range(1, count + 1):
            commits.append(
                f"commit refs/heads/main\nmark :{index}\n"
                "committer Test <test@example.com> 1700000000 +0000\ndata 4\nsave\n"
                f"from {parent}\n\n"
            )
            parent = f":{index}"
        projects.git(main["path"], "fast-import", "--quiet", input="".join(commits))

    append(6000)
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    state = push(projects, main, state)
    checkpoint = state["local_head"]
    # Losing the bounded in-memory cache must not discard persisted project checkpoints.
    projects.versioning.safe_heads.clear()
    target = projects.branch(main["id"], "target")
    append(6000)
    # A new service reads the trusted tips from instance storage, rather than losing them at restart.
    workspace = GitWorkspace(projects)
    projects.versioning = projects.remotes.workspace = workspace
    records, calls = command.records, []

    def record(path, *args, **options):
        if args[0] == "log" and "--raw" in args:
            calls.append(args)
        return records(path, *args, **options)

    monkeypatch.setattr(command, "records", record)
    state = push(projects, main, projects.remotes.status(main["id"]))
    assert state["state"] == "up_to_date"
    assert len(calls) == 1 and checkpoint in calls[0]
    assert int(projects.git(main["path"], "rev-list", "--count", "HEAD")) > 10000
    workspace.prepare(target["id"], "refs/heads/main")
    assert len(calls) == 1


def autosaves(projects, worktree, count):
    """Commit `count` canvas moves, each changing flow.json like a save from the editor."""
    flow = json.loads(projects.read_files(worktree)["flow.json"])
    parent = projects.git(worktree["path"], "rev-parse", "HEAD")
    commits = []
    for index in range(1, count + 1):
        flow["nodes"][index % len(flow["nodes"])]["position"]["x"] = index
        content = json.dumps(flow, indent=2).encode() + b"\n"
        commits.append(
            f"commit refs/heads/{worktree['branch']}\nmark :{index}\n"
            f"committer Ada <ada@example.invalid> {1700000000 + index} +0000\n"
            f"data 22\nstyle(canvas): move it\nfrom {parent if index == 1 else f':{index - 1}'}\n"
            f"M 100644 inline flow.json\ndata {len(content)}\n".encode()
            + content
            + b"\n"
        )
    projects.git(worktree["path"], "fast-import", "--quiet", input=b"".join(commits), binary=True)
    projects.git(worktree["path"], "reset", "--hard", "--quiet", "HEAD")


def test_first_push_reads_a_long_autosave_history_once(local_remote, monkeypatch):
    projects, main, _, state = local_remote
    autosaves(projects, main, 10050)
    edit(projects, main, lambda b: b["flow"]["nodes"][1]["params"].update(minimum=3))
    Path(main["path"], "README.md").write_text("Edited outside Duckpad\n")
    projects.flush(main["id"])
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    assert state["state"] == "up_to_date"
    assert int(projects.git(main["path"], "rev-list", "--count", "HEAD")) > 10050
    # Later pushes read only the commits made since.
    records, walks = command.records, []

    def record(path, *args, **options):
        if args[0] == "log" and "--raw" in args:
            walks.append(args)
        return records(path, *args, **options)

    monkeypatch.setattr(command, "records", record)
    edit(projects, main, lambda b: b["flow"]["nodes"][2].update(label="Revenue"))
    published = state["local_head"]
    state = push(projects, main, projects.remotes.status(main["id"]))
    assert state["state"] == "up_to_date" and len(walks) == 1 and published in walks[0]


def test_history_validation_refuses_more_commits_than_it_can_read(project, monkeypatch):
    from duckpad.git import workspace as module

    projects, main = project
    monkeypatch.setattr(module, "MAX_VALIDATION", 5)
    autosaves(projects, main, 5)
    head = projects.versioning.resolve(main["path"], "HEAD")
    with pytest.raises(Problem, match="more than 5 commits were never validated"):
        projects.versioning.validate_history(main["path"], head)
    projects.versioning.validate_history(main["path"], head + "~1")
    projects.versioning.validate_history(main["path"], head)


@pytest.mark.parametrize("rejection", ["hook", "stale"])
def test_real_push_porcelain_rejections_are_not_connectivity_errors(
    project, tmp_path, monkeypatch, rejection
):
    projects, main = project
    remote = tmp_path / "remote.git"
    projects.git(tmp_path, "init", "--bare", str(remote))
    # Ref names on stdout are user text: this one must not read as an authentication failure.
    branch = "refs/heads/fix-authentication"
    projects.git(main["path"], "push", str(remote), "HEAD:" + branch)
    projects.git(main["path"], "commit", "--allow-empty", "-m", "chore: update")
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'private policy detail' >&2\nexit 1\n")
    hook.chmod(0o755)
    run = command.run

    def local_transport(path, *args, settings=(), **options):
        # Exercise the real network wrapper and GitError while permitting only this local fixture.
        return run(
            path,
            *args,
            settings=[*settings, "protocol.file.allow=always", f"core.hooksPath={remote / 'hooks'}"],
            **options,
        )

    monkeypatch.setattr(command, "run", local_transport)
    lease = [f"--force-with-lease={branch}:" + "0" * 40] if rejection == "stale" else []
    with pytest.raises(Problem) as caught:
        projects.remotes.network(main["path"], "push", "--porcelain", *lease, str(remote), "HEAD:" + branch)
    assert caught.value.status == 409
    assert ("protected branch or server hook" if rejection == "hook" else "Fetch and review") in str(
        caught.value
    )
    assert "private policy detail" not in str(caught.value)
    assert "!\t" in caught.value.__cause__.stdout


def test_history_validation_checks_merge_parents_and_bounds_saved_tips(project, monkeypatch):
    from duckpad.git import workspace as module

    projects, main = project
    workspace = projects.versioning
    monkeypatch.setattr(module, "MAX_SAFE_HEADS", 2)
    for _ in range(4):
        projects.git(main["path"], "commit", "--allow-empty", "-m", "chore: save")
        workspace.validate_history(main["path"], workspace.resolve(main["path"], "HEAD"))
    assert len(workspace.safe_heads) == 2
    repository = projects.git(main["path"], "rev-parse", "--path-format=absolute", "--git-common-dir")
    assert len(projects.store.get("settings", history_cache_key(repository))["tips"]) == 2
    bad = projects.branch(main["id"], "bad")
    Path(bad["path"], "nodes").mkdir(exist_ok=True)
    Path(bad["path"], "nodes", "link.sql").symlink_to("../flow.json")
    projects.git(bad["path"], "add", "nodes/link.sql")
    projects.git(bad["path"], "commit", "-m", "chore: add link")
    bad_head = workspace.resolve(bad["path"], "HEAD")
    clean = workspace.resolve(main["path"], "HEAD")
    tree = projects.git(main["path"], "rev-parse", "HEAD^{tree}")
    merge = projects.git(main["path"], "commit-tree", tree, "-p", clean, "-p", bad_head, "-m", "Merge")
    with pytest.raises(Problem, match="unsupported files"):
        workspace.validate_history(main["path"], merge)


@pytest.mark.parametrize("operation", ["fetch", "push"])
def test_stalled_network_git_blocks_no_project_or_worktree(local_remote, services, monkeypatch, operation):
    projects, main, remote, state = local_remote
    engine = services[3]
    push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    edit(projects, main, lambda b: b["documentation"].update(project="Published"))
    state = projects.remotes.status(main["id"])
    sibling = projects.branch(main["id"], "sibling")
    other = projects.create("Other", bundle())
    network, stalled, release = projects.remotes.network, threading.Event(), threading.Event()

    def stall(path, *args, key=None):
        if args[0] == operation:
            stalled.set()
            # Bounded, so that a request waiting for this transfer fails the test instead of hanging it.
            release.wait(10)
        return network(path, *args, key=key)

    monkeypatch.setattr(projects.remotes, "network", stall)
    call = {
        "fetch": lambda: projects.remotes.fetch(main["id"], state["config_revision"]),
        "push": lambda: push(projects, main, state),
    }[operation]
    outcome = {}
    transfer = threading.Thread(target=lambda: outcome.update(state=call()))
    transfer.start()
    try:
        assert stalled.wait(10)
        # Saves and statuses of another project, another worktree and the same worktree proceed.
        for worktree in (other, sibling, main):
            edit(projects, worktree, lambda b: b["documentation"].update(project="Saved meanwhile"))
            snapshot = projects.snapshot(worktree["id"], committed=True)
            assert snapshot["bundle"]["documentation"]["project"] == "Saved meanwhile"
            projects.remotes.status(worktree["id"])
            engine.statuses(worktree["id"], "dev")
        assert transfer.is_alive() and not release.is_set()
    finally:
        release.set()
        transfer.join(10)
    assert outcome["state"]["state"] == "ahead"
    if operation == "push":
        assert projects.git(remote, "rev-parse", "main") == state["local_head"]


def test_fetch_installs_refs_only_without_concurrent_configuration_changes(local_remote, monkeypatch):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    other = projects.branch(main["id"], "other")
    edit(projects, other, lambda b: b["documentation"].update(project="Remote"))
    projects.git(other["path"], "push", str(remote), "HEAD:main")
    origin = projects.remotes.refs(main["path"], "refs/remotes/origin/")
    network = projects.remotes.network

    def reconfigure(path, *args, key=None):
        result = network(path, *args, key=key)
        # The transfer runs without the repository lock, so origin can be reconfigured meanwhile.
        projects.remotes.configure(main["id"], state["url"], "renamed", state["config_revision"])
        return result

    monkeypatch.setattr(projects.remotes, "network", reconfigure)
    with pytest.raises(Problem, match="configuration"):
        projects.remotes.fetch(main["id"], state["config_revision"])
    assert projects.remotes.refs(main["path"], "refs/remotes/origin/") == origin
    assert projects.remotes.config(main)["mappings"] == {"main": "renamed"}
    assert not projects.remotes.refs(main["path"], "refs/duckpad/")


def test_fetch_replaces_a_deleted_branch_with_a_nested_one(local_remote):
    projects, main, remote, state = local_remote
    state = push(projects, main, projects.remotes.fetch(main["id"], state["config_revision"]))
    projects.git(remote, "branch", "feature", "main")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    projects.git(remote, "branch", "-D", "feature")
    projects.git(remote, "branch", "feature/nested", "main")
    state = projects.remotes.fetch(main["id"], state["config_revision"])
    assert set(projects.remotes.refs(main["path"], "refs/remotes/origin/")) == {"main", "feature/nested"}
    assert state["state"] == "up_to_date"


def test_commit_comparison_shows_only_project_definitions(project):
    projects, main = project
    template = Path(main["path"], "templates", "orders.sql")
    template.write_text(template.read_text().replace("SELECT 1 AS amount", "SELECT 2 AS amount"))
    Path(main["path"], "secret.txt").write_text("private value")
    projects.git(main["path"], "add", "secret.txt", "templates/orders.sql")
    projects.git(main["path"], "commit", "-m", "chore: external commit")
    comparison = projects.versioning.compare(main["id"], "HEAD~1", "HEAD")
    assert comparison["b"]["message"] == "chore: external commit"
    assert "SELECT 2 AS amount" in json.dumps(comparison["entities"])
    assert "secret.txt" not in json.dumps(comparison) and "private value" not in json.dumps(comparison)
    Path(main["path"], "secret.txt").write_text("another private value")
    projects.git(main["path"], "commit", "-am", "chore: change only an external file")
    comparison = projects.versioning.compare(main["id"], "HEAD~1", "HEAD")
    assert comparison["b"]["message"] == "chore: change only an external file"
    assert not comparison["counts"].get("modified") and "private value" not in json.dumps(comparison)


def test_network_errors_never_echo_authentication_material(project, monkeypatch):
    projects, main = project

    def failure(*args, **kwargs):
        return subprocess.CompletedProcess(
            args[0], 128, "", "Authentication failed https://user:secret@example.com/repo"
        )

    monkeypatch.setattr(subprocess, "run", failure)
    with pytest.raises(Problem, match="requires authentication") as caught:
        projects.remotes.network(main["path"], "ls-remote", "https://example.com/repo")
    assert "secret" not in str(caught.value)
    with pytest.raises(Problem, match="authentication failed") as caught:
        projects.remotes.network(main["path"], "ls-remote", "git@example.com:repo", key="private")
    assert "secret" not in str(caught.value)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 30)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(Problem, match="timed out"):
        projects.remotes.network(main["path"], "fetch", "https://example.com/repo")


def test_integration_locks_both_reviewed_heads_during_checkout(project, monkeypatch):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Reviewed"))
    review = projects.versioning.prepare(main["id"], "refs/heads/feature")
    run = projects.versioning.run
    attempts = []

    def concurrent(path, *args, **kwargs):
        if args[:3] == ("read-tree", "-m", "-u"):
            for ref in ("main", "feature"):
                result = subprocess.run(
                    ["git", "-C", path, "update-ref", "refs/heads/" + ref, review["source_head"]],
                    capture_output=True,
                )
                attempts.append(result.returncode)
        return run(path, *args, **kwargs)

    monkeypatch.setattr(projects.versioning, "run", concurrent)
    merged = apply(projects, review)
    assert len(attempts) == 2 and all(attempts)
    assert merged["bundle"]["documentation"]["project"] == "Reviewed"


def test_branch_rows_describe_the_last_change_and_the_branch_they_merge_into(project):
    projects, main = project
    marie = {"name": "marie", "email": "marie@users.duckpad.invalid"}
    feature = projects.branch(main["id"], "feature")
    rows = {b["name"]: b for b in projects.versioning.branches(main["id"])}
    assert rows["main"]["base"] is None and not rows["main"]["untouched"]
    assert rows["feature"]["untouched"]
    assert rows["feature"]["base"] == {
        "branch": "main",
        "commit": rows["main"]["head"],
        "ahead": 0,
        "behind": 0,
        "conflicts": 0,
    }
    with commit_author(marie):
        edit(projects, feature, lambda b: b["documentation"].update(project="Feature notes"))
    edit(projects, main, lambda b: b["flow"]["nodes"][0].update(label="Orders table"))
    rows = {b["name"]: b for b in projects.versioning.branches(main["id"])}
    row = rows["feature"]
    assert not row["untouched"] and not row["edit_conflicts"]
    assert row["author"] == "marie" and row["message"] == last_message(projects, feature).splitlines()[0]
    assert datetime.fromisoformat(row["date"]).tzinfo
    # Independent changes on both sides merge without a choice.
    assert row["base"]["ahead"] == 1 and row["base"]["behind"] == 1 and row["base"]["conflicts"] == 0
    edit(projects, main, lambda b: b["documentation"].update(project="Main notes"))
    row = next(b for b in projects.versioning.branches(main["id"]) if b["name"] == "feature")
    assert row["base"]["behind"] == 2 and row["base"]["conflicts"] == 1
    # A branch started from the tip of another local branch merges back into it.
    projects.branch(main["id"], "child", "feature")
    rows = {b["name"]: b for b in projects.versioning.branches(main["id"])}
    assert rows["child"]["base"]["branch"] == "feature" and rows["child"]["untouched"]
    assert projects.git(main["path"], "config", "--get", "branch.child.duckpad-origin") == "feature"
    # The versions a branch has that another lacks, as the synchronization tab lists them.
    history = projects.versioning.history(main["id"], "refs/heads/feature", exclude="refs/heads/main")
    assert [item["commit"] for item in history["items"]] == [row["head"]]


def test_cleanup_refusals_carry_codes_the_interface_translates(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Unmerged"))
    rows = {b["name"]: b for b in projects.versioning.branches(main["id"], main["id"])}
    assert rows["feature"]["cleanup_detail"] == {"code": "branch_unmerged", "branch": "main"}
    assert rows["main"]["cleanup_detail"] == {"code": "branch_protected"}


def test_opening_a_remote_branch_keeps_its_changes_against_main(project):
    projects, main = project
    feature = projects.branch(main["id"], "feature")
    edit(projects, feature, lambda b: b["documentation"].update(project="Remote work"))
    remote_head = projects.git(feature["path"], "rev-parse", "HEAD")
    # Simulate a branch fetched from origin that no local branch tracks yet.
    projects.git(main["path"], "update-ref", "refs/remotes/origin/hotfix", remote_head)
    # Even when opened from another feature branch, it merges into main and keeps its commits visible.
    projects.branch(feature["id"], "hotfix", "refs/remotes/origin/hotfix")
    rows = {b["name"]: b for b in projects.versioning.branches(main["id"])}
    assert not rows["hotfix"]["untouched"]
    assert rows["hotfix"]["base"]["branch"] == "main"
    assert rows["hotfix"]["base"]["ahead"] == 1
