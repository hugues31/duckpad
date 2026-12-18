"""Saves never lose an edit: external writes during a save, resent refused proposals, big integers."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from duckpad import projects as project_module
from duckpad.app import create_app
from duckpad.comparison import CommitContext
from duckpad.projects import QUIET_PERIOD
from duckpad.util import Problem, dumps

ACCOUNT = 9007199254740993


def observe_after_quiet_period(projects, worktree):
    """Run the watcher twice, as if the changes it notices had been quiet for QUIET_PERIOD."""
    with projects.locked(worktree["id"]):
        projects._observe(worktree)
        if worktree["id"] in projects.pending:
            projects.pending[worktree["id"]] -= QUIET_PERIOD + 1
        projects._observe(worktree)


def described(files, description):
    flow = json.loads(files["flow.json"])
    flow["description"] = description
    return {**files, "flow.json": dumps(flow)}


def committed(projects, worktree, name):
    head = projects.git(worktree["path"], "rev-parse", "HEAD")
    return projects.revision_files(worktree["path"], head)[name]


def test_an_external_edit_made_while_a_save_merges_is_kept(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("External edit")
    path = Path(worktree["path"])
    before = projects.snapshot(worktree["id"])
    contracts = project_module.remember_contracts
    edits = 0

    def edited_meanwhile(files):
        # An editor such as VS Code saves the README while the save validates its files.
        nonlocal edits
        edits += 1
        if edits == 1:
            (path / "README.md").write_text("Written in another editor\n")
        return contracts(files)

    monkeypatch.setattr(project_module, "remember_contracts", edited_meanwhile)
    saved = projects.write(worktree["id"], before["revision"], described(before["files"], "Saved here"))

    assert edits == 2
    assert (path / "README.md").read_text() == "Written in another editor\n"
    assert committed(projects, worktree, "README.md") == "Written in another editor\n"
    assert json.loads(saved["files"]["flow.json"])["description"] == "Saved here"
    assert projects.git(path, "status", "--porcelain") == ""


def test_an_external_edit_made_during_the_external_commit_is_kept(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("External edit")
    path = Path(worktree["path"])
    before = projects.snapshot(worktree["id"])
    # An earlier external edit is still uncommitted, so the save commits it first.
    (path / "README.md").write_text("First external edit\n")
    commit = projects._commit
    edits = 0

    def edited_meanwhile(location, context=CommitContext.SAVE, **options):
        nonlocal edits
        result = commit(location, context, **options)
        if context is CommitContext.EXTERNAL and not edits:
            edits += 1
            (path / "README.md").write_text("Second external edit\n")
        return result

    monkeypatch.setattr(projects, "_commit", edited_meanwhile)
    projects.write(worktree["id"], before["revision"], described(before["files"], "Saved here"))

    assert committed(projects, worktree, "README.md") == "Second external edit\n"
    assert json.loads(committed(projects, worktree, "flow.json"))["description"] == "Saved here"


def test_files_changing_continuously_refuse_the_save_and_keep_every_edit(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("External edit")
    path = Path(worktree["path"])
    before = projects.snapshot(worktree["id"])
    head = projects.git(path, "rev-parse", "HEAD")
    contracts = project_module.remember_contracts
    edits = 0

    def always_edited(files):
        nonlocal edits
        edits += 1
        (path / "README.md").write_text(f"External edit {edits}\n")
        return contracts(files)

    monkeypatch.setattr(project_module, "remember_contracts", always_edited)
    with pytest.raises(Problem) as refused:
        projects.write(worktree["id"], before["revision"], described(before["files"], "Saved here"))

    assert refused.value.status == 409
    assert (path / "README.md").read_text() == f"External edit {edits}\n"
    assert projects.git(path, "rev-parse", "HEAD") == head


def test_an_edit_right_after_a_save_is_committed_by_the_watcher(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("External edit")
    path = Path(worktree["path"])
    before = projects.snapshot(worktree["id"])
    commit = projects._commit

    def edited_after(location, context=CommitContext.SAVE, **options):
        result = commit(location, context, **options)
        if context is CommitContext.SAVE:
            (path / "README.md").write_text("Saved just after\n")
        return result

    with monkeypatch.context() as patched:
        patched.setattr(projects, "_commit", edited_after)
        projects.write(worktree["id"], before["revision"], described(before["files"], "Saved here"))
    observe_after_quiet_period(projects, worktree)

    assert committed(projects, worktree, "README.md") == "Saved just after\n"
    assert projects.git(path, "status", "--porcelain") == ""


def test_resending_a_refused_proposal_keeps_one_conflict(services):
    store, projects, _, _ = services
    worktree = projects.create("Conflicts")
    stale = projects.snapshot(worktree["id"])
    projects.write(worktree["id"], stale["revision"], described(stale["files"], "Saved by Bob"))
    proposal = described(stale["files"], "Saved by Alice")

    retained = []
    for _ in range(3):
        with pytest.raises(Problem) as refused:
            projects.write(worktree["id"], stale["revision"], proposal)
        assert refused.value.status == 409
        retained.append(refused.value.detail["id"])

    assert len(set(retained)) == 1
    assert [conflict["id"] for conflict in store.conflicts(worktree["id"])] == retained[:1]
    # Another proposal is another conflict.
    with pytest.raises(Problem):
        projects.write(worktree["id"], stale["revision"], described(stale["files"], "Saved by Carol"))
    assert len(store.conflicts(worktree["id"])) == 2


def browser_json(response):
    """Parse a response as a browser does: numbers are doubles."""
    return json.loads(response.text, parse_int=lambda text: int(float(text)))


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        yield client


def test_a_browser_save_keeps_integers_beyond_two_to_the_53(client):
    worktree = client.post("/api/projects", json={"name": "Accounts"}).json()["id"]
    created = client.get(f"/api/worktrees/{worktree}").json()
    variables = {
        "account_id": {"type": "number", "default": ACCOUNT},
        "region": {"type": "text", "default": "north"},
    }
    files = {**created["files"], "variables.json": json.dumps(variables)}
    saved = client.put(f"/api/worktrees/{worktree}", json={"revision": created["revision"], "files": files})
    assert saved.status_code == 200, saved.text

    snapshot = browser_json(client.get(f"/api/worktrees/{worktree}"))
    assert snapshot["bundle"]["variables"]["account_id"]["default"] == ACCOUNT - 1
    # The browser edits another variable and sends the whole bundle back.
    bundle = snapshot["bundle"]
    bundle["variables"]["region"]["default"] = "south"
    edited = client.put(
        f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "bundle": bundle}
    )
    assert edited.status_code == 200, edited.text

    saved = json.loads(edited.json()["files"]["variables.json"])
    assert saved["account_id"]["default"] == ACCOUNT
    assert saved["region"]["default"] == "south"


def test_removing_an_entry_of_a_list_keeps_the_exact_integers_of_the_others(client):
    worktree = client.post("/api/projects", json={"name": "Accounts"}).json()["id"]
    created = client.get(f"/api/worktrees/{worktree}").json()
    variables = {"ids": {"type": "list<number>", "default": [ACCOUNT, ACCOUNT + 2]}}
    files = {**created["files"], "variables.json": json.dumps(variables)}
    client.put(f"/api/worktrees/{worktree}", json={"revision": created["revision"], "files": files})

    snapshot = browser_json(client.get(f"/api/worktrees/{worktree}"))
    bundle = snapshot["bundle"]
    # The browser removes the first entry: the second one shifts to its place.
    del bundle["variables"]["ids"]["default"][0]
    edited = client.put(
        f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "bundle": bundle}
    )

    assert edited.status_code == 200, edited.text
    assert json.loads(edited.json()["files"]["variables.json"])["ids"]["default"] == [ACCOUNT + 2]


def test_a_browser_save_can_still_change_a_large_integer(client):
    worktree = client.post("/api/projects", json={"name": "Accounts"}).json()["id"]
    created = client.get(f"/api/worktrees/{worktree}").json()
    variables = {"account_id": {"type": "number", "default": ACCOUNT}}
    files = {**created["files"], "variables.json": json.dumps(variables)}
    client.put(f"/api/worktrees/{worktree}", json={"revision": created["revision"], "files": files})

    snapshot = browser_json(client.get(f"/api/worktrees/{worktree}"))
    bundle = snapshot["bundle"]
    bundle["variables"]["account_id"]["default"] = 42
    edited = client.put(
        f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "bundle": bundle}
    )

    assert json.loads(edited.json()["files"]["variables.json"])["account_id"]["default"] == 42
