"""What the editor and the watcher poll: unchanged snapshots and files cost no reading."""

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from duckpad import projects as project_module
from duckpad.app import create_app
from duckpad.util import dumps


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        yield client


def test_an_unchanged_snapshot_is_not_downloaded_again(client):
    worktree = client.post("/api/projects", json={"name": "Polled"}).json()["id"]
    first = client.get(f"/api/worktrees/{worktree}")
    tag = first.headers["etag"]

    unchanged = client.get(f"/api/worktrees/{worktree}", headers={"If-None-Match": tag})
    assert unchanged.status_code == 304
    assert unchanged.content == b""

    snapshot = first.json()
    flow = json.loads(snapshot["files"]["flow.json"])
    flow["description"] = "Changed"
    client.put(
        f"/api/worktrees/{worktree}",
        json={"revision": snapshot["revision"], "files": {**snapshot["files"], "flow.json": dumps(flow)}},
    )
    changed = client.get(f"/api/worktrees/{worktree}", headers={"If-None-Match": tag})
    assert changed.status_code == 200
    assert changed.headers["etag"] != tag


def settle(path):
    """Date every file of a folder a minute back, as files the watcher has seen for a while."""
    past = time.time_ns() - 60_000_000_000
    for file in Path(path).rglob("*"):
        if file.is_file() and ".git" not in file.parts:
            os.utime(file, ns=(past, past))


def test_the_watcher_reads_only_the_files_that_changed(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("Watched")
    path = Path(worktree["path"])
    (path / "nodes").mkdir()
    for index in range(20):
        (path / f"nodes/n{index}.sql").write_text(f"SELECT {index};\n")
    settle(path)
    first = projects.read_files(worktree)
    reads = []
    decode = project_module.decode
    monkeypatch.setattr(
        project_module, "decode", lambda name, content: reads.append(name) or decode(name, content)
    )

    assert projects.read_files(worktree) == first
    assert reads == []

    (path / "nodes/n3.sql").write_text("SELECT 'changed';\n")
    files = projects.read_files(worktree)
    assert reads == ["nodes/n3.sql"]
    assert files == {**first, "nodes/n3.sql": "SELECT 'changed';\n"}


def test_a_file_rewritten_within_one_clock_tick_is_read_again(services):
    _, projects, _, _ = services
    worktree = projects.create("Watched")
    readme = Path(worktree["path"], "README.md")
    readme.write_text("First text\n")
    written = readme.stat().st_mtime_ns
    assert projects.read_files(worktree)["README.md"] == "First text\n"

    # Same size, same inode and, on a coarse clock, the same modification time.
    with readme.open("r+") as file:
        file.write("Later text\n")
    os.utime(readme, ns=(written, written))
    assert projects.read_files(worktree)["README.md"] == "Later text\n"


def test_a_rewrite_that_restores_the_modification_time_is_read_again(services):
    _, projects, _, _ = services
    worktree = projects.create("Watched")
    readme = Path(worktree["path"], "README.md")
    readme.write_text("AAAA\n")
    settle(worktree["path"])
    written = readme.stat().st_mtime_ns
    assert projects.read_files(worktree)["README.md"] == "AAAA\n"

    # As rsync --inplace -t or touch -r do: only the change time tells.
    time.sleep(0.01)
    readme.write_text("BBBB\n")
    os.utime(readme, ns=(written, written))
    assert projects.read_files(worktree)["README.md"] == "BBBB\n"


def test_a_save_rewrites_only_the_files_it_changes(services, monkeypatch):
    _, projects, _, _ = services
    worktree = projects.create("Watched")
    path = Path(worktree["path"])
    snapshot = projects.snapshot(worktree["id"])
    files = {**snapshot["files"], **{f"nodes/n{index}.sql": f"SELECT {index};\n" for index in range(20)}}
    saved = projects.write(worktree["id"], snapshot["revision"], files)
    settle(path)
    projects.read_files(worktree)
    identity = {
        name: ((path / name).stat().st_ino, (path / name).stat().st_mtime_ns) for name in saved["files"]
    }

    flow = json.loads(saved["files"]["flow.json"])
    flow["description"] = "Only the flow changes"
    projects.write(worktree["id"], saved["revision"], {**saved["files"], "flow.json": dumps(flow)})
    rewritten = sorted(
        name
        for name, (inode, time_ns) in identity.items()
        if (path / name).stat().st_ino != inode or (path / name).stat().st_mtime_ns != time_ns
    )
    assert rewritten == ["flow.json"]
    # The watcher then reads that file again, and only that one.
    reads = []
    decode = project_module.decode
    monkeypatch.setattr(
        project_module, "decode", lambda name, content: reads.append(name) or decode(name, content)
    )
    projects.read_files(worktree)
    assert reads == ["flow.json"]
