"""Reject oversized request bodies before the server reads, parses or spools their content."""

import asyncio
import json
import tracemalloc

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from duckpad.api.http import MAX_UPLOAD_BYTES
from duckpad.app import create_app
from duckpad.archive import MAX_ARCHIVE_BYTES
from duckpad.extensions import MAX_UPLOAD_BYTES as MAX_EXTENSION_BYTES
from duckpad.uploads import MAX_PUBLIC_REQUEST_BYTES, MAX_REQUEST_BYTES

MIB = 1024 * 1024


@pytest.fixture
def uploads(tmp_path):
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "admin", "password": app.state.auth.initial_password})
        worktree = client.post("/api/projects", json={"name": "Uploads"}).json()["id"]
        yield client, worktree


@pytest.mark.parametrize(
    ("route", "limit"),
    [
        ("/api/projects/import", MAX_ARCHIVE_BYTES),
        ("/api/extensions/import", MAX_EXTENSION_BYTES),
        ("/api/worktrees/{worktree}/uploads", MAX_UPLOAD_BYTES),
    ],
)
def test_upload_admission_precedes_multipart_parsing(uploads, monkeypatch, route, limit):
    client, worktree = uploads

    def never(*args, **kwargs):
        raise AssertionError("Rejected uploads must not read or spool the body")

    monkeypatch.setattr(Request, "form", never)
    for headers, status in (
        ({"Content-Length": str(limit + 1)}, 413),
        ({"Content-Length": "9" * 5000}, 413),
        ({"Content-Length": "invalid"}, 411),
        ({"Transfer-Encoding": "chunked"}, 411),
    ):
        response = client.post(route.format(worktree=worktree), content=b"not read", headers=headers)
        assert response.status_code == status, response.text


def post_stream(app, path, size, headers=()):
    """POST `size` bytes through the ASGI interface; return the status and the bytes the app read."""
    chunk, read, messages = b"x" * MIB, 0, []

    async def receive():
        nonlocal read
        if read >= size:
            return {"type": "http.request", "body": b"", "more_body": False}
        read += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": read < size}

    async def send(message):
        messages.append(message)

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
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"), *headers],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], json.loads(body), read


def test_anonymous_bodies_are_refused_without_being_read(tmp_path):
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app):
        tracemalloc.start()
        try:
            # Streamed without a declared length, then declared: the server stops at the limit.
            for headers in ((), ((b"content-length", str(64 * MIB).encode()),)):
                status, problem, read = post_stream(app, "/api/login", 64 * MIB, headers)
                assert (status, problem["error"]) == (413, "Requests are limited to 64 KiB")
                assert read <= (MAX_PUBLIC_REQUEST_BYTES + MIB if not headers else 0)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 8 * MIB


def test_signed_in_bodies_have_a_default_limit_that_upload_and_save_routes_raise(uploads):
    client, worktree = uploads
    oversized = {"name": "x" * (MAX_REQUEST_BYTES + 1)}
    response = client.post("/api/projects", json=oversized)
    assert (response.status_code, response.json()["error"]) == (413, "Requests are limited to 8 MiB")
    snapshot = client.get(f"/api/worktrees/{worktree}").json()
    files = {**snapshot["files"], "README.md": "x" * (MAX_REQUEST_BYTES + MIB)}
    saved = client.put(f"/api/worktrees/{worktree}", json={"revision": snapshot["revision"], "files": files})
    assert saved.status_code == 200, saved.text[:200]
    # Resolving a conflict sends the whole project too: the body is read, then the conflict is unknown.
    resolved = client.post("/api/conflicts/missing/resolve", json={"choice": "combined", "files": files})
    assert resolved.status_code != 413, resolved.text[:200]
    upload = client.post(
        f"/api/worktrees/{worktree}/uploads", files={"file": ("large.csv", b"a\n" + b"1\n" * (5 * MIB))}
    )
    assert upload.status_code == 200, upload.text


def test_credentials_are_bounded_before_any_password_check(uploads, monkeypatch):
    client, _ = uploads
    from duckpad.auth import Auth

    def never(*args):
        raise AssertionError("Oversized credentials must not reach the password derivation")

    monkeypatch.setattr(Auth, "hash_password", staticmethod(never))
    for path, body in (
        ("/api/login", {"username": "admin", "password": "x" * 1025}),
        ("/api/login", {"username": "u" * 65, "password": "password"}),
        ("/api/setup", {"token": "t" * 257, "password": "x" * 20}),
        ("/api/password", {"current": "x" * 1025, "password": "y" * 20}),
    ):
        assert client.post(path, json=body).status_code == 422, path
