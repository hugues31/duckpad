"""The editor polls its snapshot every second: an unchanged snapshot costs no download."""

import json

import pytest
from fastapi.testclient import TestClient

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
