"""External-agent workflow, denied access, stored approvals and real stdio and HTTP interoperability."""

import asyncio
import contextlib
import json
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx2
import pytest
import uvicorn
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from duckpad import agent_api, mcp_server, run_approvals
from duckpad.api.security import PUBLIC_API_PATHS
from duckpad.app import create_app
from duckpad.auth import AGENT_ONLY, CATALOG_ONLY
from duckpad.client_options import FAILED, REFUSED, UNREACHABLE
from duckpad.util import from_now

PASSWORD = "agent-test-password"


@pytest.fixture
def instance(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, trusted_local=True)
    with TestClient(app) as browser:
        assert (
            browser.post(
                "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
            ).status_code
            == 200
        )
        tree = browser.post("/api/projects", json={"name": "Agent test"}).json()
        actor = app.state.auth.create_user("agent", PASSWORD)
        app.state.access.member(tree["project"], actor["id"], "editor")
        # Limited to the agent API, as recommended for agents: every workflow below uses it.
        token = app.state.auth.create_api_token(actor, actor["id"], "Agent", scope="agent")
        yield app, browser, tree, actor, token


def call(instance, name, /, **args):
    _, browser, tree, _, token = instance
    response = browser.post(
        "/api/agent/tools/" + name,
        headers={"Authorization": "Bearer " + token["token"]},
        json={"worktree": tree["id"], **args},
    )
    assert response.status_code == 200, response.text
    return response.json()


def result(instance, name, /, **args):
    response = call(instance, name, **args)
    assert response["ok"], response
    return response["result"]


def seed(instance, sql="-- @output result\nSELECT 42 AS value;"):
    revision = result(instance, "validate_project")["revision"]
    return result(
        instance, "edit_flow", revision=revision, nodes=[{"operation": "add", "id": "answer", "sql": sql}]
    )


def review_api(receipt):
    """The API behind the page that the review path opens in the application."""
    assert receipt["review_path"] == "/run-approvals/" + receipt["id"]
    return "/api" + receipt["review_path"]


def approve(browser, receipt, decision="approve"):
    page = browser.get(review_api(receipt))
    assert page.status_code == 200, page.text
    assert page.json()["status"] == "pending"
    response = browser.post(review_api(receipt) + "/decision", json={"approve": decision == "approve"})
    assert response.status_code == 200, response.text
    return response.json()


def test_edit_validation_revision_and_git_history(instance):
    app, _, tree, _, _ = instance
    original = result(instance, "validate_project")
    branch = result(instance, "create_branch", name="agent/change")
    assert set(branch) == {"id", "project", "branch"}
    saved = seed(instance)
    assert saved["commit"] != original["commit"]
    assert result(instance, "validate_project")["valid"]
    assert result(instance, "read_flow", section="nodes")["items"][0]["id"] == "answer"
    stale = call(
        instance,
        "write_sql",
        node="answer",
        sql="-- @output result\nSELECT 0 AS value;",
        revision=original["revision"],
    )
    assert stale["error"]["status"] == 409
    invalid = call(
        instance,
        "edit_flow",
        revision=saved["revision"],
        edges=[{"operation": "connect", "id": "bad", "source": "missing", "target": "answer"}],
    )
    assert invalid["error"]["status"] == 422
    assert invalid["error"]["details"]
    assert result(instance, "validate_project")["commit"] == saved["commit"]
    unknown = call(instance, "edit_flow", revision=saved["revision"], unexpected=True)
    assert unknown["error"]["status"] == 422
    history = result(instance, "read_history")
    assert saved["commit"] in json.dumps(history)
    snapshot = app.state.services.projects.snapshot(tree["id"])
    assert snapshot["bundle"]["flow"]["edges"] == []


def test_documentation_variables_and_search_through_the_shared_registry(instance):
    """Tools the assistant offers reach external agents with the same validators and Git writer."""
    app, _, tree, _, _ = instance
    saved = seed(instance)
    documented = result(
        instance,
        "write_documentation",
        revision=saved["revision"],
        entry={"section": "nodes", "node": "answer", "text": "The answer to everything."},
    )
    assert documented["commit"] != saved["commit"]
    stale = call(
        instance,
        "edit_variable",
        revision=saved["revision"],
        change={"operation": "create", "name": "region", "definition": {"type": "text"}},
    )
    assert stale["error"]["status"] == 409
    declared = result(
        instance,
        "edit_variable",
        revision=documented["revision"],
        change={"operation": "create", "name": "region", "definition": {"type": "text"}},
    )
    bundle = app.state.services.projects.snapshot(tree["id"])["bundle"]
    assert bundle["documentation"]["nodes"]["answer"] == "The answer to everything."
    assert "region" in bundle["variables"]
    assert declared["commit"] in json.dumps(result(instance, "read_history"))
    found = result(instance, "search_project", query="everything")
    assert found["items"], found


def test_permissions_tokens_and_hidden_projects(instance):
    app, browser, tree, actor, token = instance
    seed(instance)
    other = browser.post("/api/projects", json={"name": "Private"}).json()
    listed = result(instance, "list_projects")
    assert [p["id"] for p in listed["items"]] == [tree["project"]]
    assert call(instance, "read_flow", worktree=other["id"], section="nodes")["error"]["status"] == 404
    revision = result(instance, "validate_project")["revision"]
    app.state.access.member(tree["project"], actor["id"], "reader")
    for name, args in [
        ("create_branch", {"name": "forbidden"}),
        ("edit_flow", {"revision": revision, "nodes": []}),
        ("request_run", {}),
        ("launch_approved_run", {"approval": "unknown"}),
        ("cancel_run", {"run": "unknown"}),
    ]:
        assert call(instance, name, **args)["error"]["status"] == 403
    assert result(instance, "validate_project")["valid"]
    app.state.services.store.delete("api_token", token["id"])
    assert (
        browser.get("/api/agent/tools", headers={"Authorization": "Bearer " + token["token"]}).status_code
        == 401
    )
    assert browser.get("/api/agent/tools").status_code == 401


def test_approval_is_human_only_bound_and_consumed(instance):
    app, browser, tree, actor, token = instance
    seed(instance)
    pending = result(instance, "request_run", environment="prod")
    assert pending["plan"]["confirm_before_run"]
    assert call(instance, "launch_approved_run", approval=pending["id"])["error"]["status"] == 403
    # No token answers for a person: neither the agent's, nor one that opens the whole API.
    full = app.state.auth.create_api_token(actor, actor["id"], "Automation")
    for secret, message in ((token["token"], AGENT_ONLY), (full["token"], "sign in interactively")):
        bearer = {"Authorization": "Bearer " + secret}
        for response in (
            browser.get(review_api(pending), headers=bearer),
            browser.post(review_api(pending) + "/decision", json={"approve": True}, headers=bearer),
        ):
            assert response.status_code == 403 and message in response.json()["error"]
    # Editors of the branch decide; a reader cannot open the request.
    reader = app.state.auth.create_user("reader", PASSWORD)
    app.state.access.member(tree["project"], reader["id"], "reader")
    # Entering a second client would run the application's shutdown when it closes.
    other = TestClient(app)
    assert other.post("/api/login", json={"username": "reader", "password": PASSWORD}).is_success
    assert other.get(review_api(pending)).status_code == 403
    assert other.post(review_api(pending) + "/decision", json={"approve": True}).status_code == 403
    assert other.get("/api/workspace").json()["run_approvals"] == []
    (waiting,) = browser.get("/api/workspace").json()["run_approvals"]
    assert waiting == {
        "id": pending["id"],
        "worktree": tree["id"],
        "branch": "main",
        "environment": "prod",
        "expires": pending["expires"],
        "requester": {"id": actor["id"], "username": "agent", "service": False, "token_name": "Agent"},
    }
    answered = approve(browser, pending)
    assert (answered["status"], answered["reviewer"]["username"]) == ("approved", "admin")
    assert browser.get("/api/workspace").json()["run_approvals"] == []
    assert browser.post(review_api(pending) + "/decision", json={"approve": False}).status_code == 409
    current = result(instance, "validate_project")
    result(
        instance,
        "write_sql",
        node="answer",
        sql="-- @output result\nSELECT 43 AS value;",
        revision=current["revision"],
    )
    refused = call(instance, "launch_approved_run", approval=pending["id"])
    assert refused["error"]["status"] == 409
    assert result(instance, "read_approval", approval=pending["id"])["consumed"]
    declined = result(instance, "request_run")
    approve(browser, declined, "decline")
    assert call(instance, "launch_approved_run", approval=declined["id"])["error"]["status"] == 403
    store = app.state.services.store

    def expire(receipt, since=1):
        record = store.get("run_approval", receipt["id"])
        store.put("run_approval", receipt["id"], {**record, "expires": from_now(-since)})

    expire(declined)
    assert call(instance, "read_approval", approval=declined["id"])["error"]["status"] == 404
    # The agent's request is over, and the decision stays readable.
    assert browser.get(review_api(declined)).json()["status"] == "declined"
    # A request nobody answered in time is gone for everyone, and the next request removes it.
    ignored = result(instance, "request_run")
    expire(ignored)
    assert browser.get(review_api(ignored)).status_code == 404
    assert browser.post(review_api(ignored) + "/decision", json={"approve": True}).status_code == 404
    result(instance, "request_run")
    assert store.get("run_approval", ignored["id"]) is None
    assert store.get("run_approval", declined["id"])["decision"] is False
    # Answered requests are kept for 30 days after their expiry.
    expire(declined, run_approvals.RETENTION + 1)
    result(instance, "request_run")
    assert store.get("run_approval", declined["id"]) is None


def test_busy_cancellation_and_replay(instance, monkeypatch):
    app, browser, _, _, _ = instance
    seed(instance)
    entered, release = threading.Event(), threading.Event()
    execute = app.state.services.engine.runs._execute

    def pause(*args):
        entered.set()
        assert release.wait(10)
        execute(*args)

    monkeypatch.setattr(app.state.services.engine.runs, "_execute", pause)
    first, second = result(instance, "request_run"), result(instance, "request_run")
    approve(browser, first)
    approve(browser, second)
    try:
        run = result(instance, "launch_approved_run", approval=first["id"])
        assert entered.wait(5)
        assert result(instance, "launch_approved_run", approval=first["id"])["id"] == run["id"]
        assert call(instance, "launch_approved_run", approval=second["id"])["error"]["status"] == 409
        assert result(instance, "cancel_run", run=run["id"])["status"] in ("canceling", "canceled")
    finally:
        release.set()
    assert result(instance, "wait_for_run", run=run["id"], seconds=10)["status"] == "canceled"
    # Nothing started for the busy refusal: its approval still launches once the worktree is free.
    assert not result(instance, "read_approval", approval=second["id"])["consumed"]
    later = result(instance, "launch_approved_run", approval=second["id"])
    assert result(instance, "wait_for_run", run=later["id"], seconds=10)["status"] == "success"


def test_secrets_redacted_in_definitions_results_and_errors(instance):
    app, browser, _, _, _ = instance
    store = app.state.services.store
    secret = "private-connection-password"
    # A retained secret stays private even when its connector no longer declares that parameter.
    store.put(
        "connection",
        "private",
        {
            "id": "private",
            "name": "Secret",
            "connector": "local",
            "secret_fields": ["password"],
            "environments": {"dev": {"password": secret}},
        },
    )
    seed(instance, f"-- @output result\nSELECT '{secret}' AS value;")
    assert secret not in json.dumps(result(instance, "read_sql", node="answer"))
    assert "[redacted]" in json.dumps(result(instance, "read_sql", node="answer"))
    tail = result(instance, "read_file", path="nodes/answer.sql", offset=33)
    assert "connection-password" not in tail["text"]
    error = call(instance, "write_sql", node=secret, sql="SELECT 1;", revision="bad")
    assert secret not in json.dumps(error)
    pending = result(instance, "request_run")
    approve(browser, pending)
    run = result(instance, "launch_approved_run", approval=pending["id"])
    assert result(instance, "wait_for_run", run=run["id"], seconds=10)["status"] == "success"
    assert secret not in json.dumps(result(instance, "preview_output", node="answer"))
    aggregate = result(
        instance, "aggregate_output", node="answer", measures=[{"function": "min", "column": "value"}]
    )
    assert aggregate["rows"] == [{"min_value": "[redacted]"}]


def test_approval_token_binding_and_environment_change(instance):
    app, browser, _, actor, _ = instance
    seed(instance)
    pending = result(instance, "request_run")
    second = app.state.auth.create_api_token(actor, actor["id"], "Another client")
    other = (*instance[:4], second)
    assert call(other, "read_approval", approval=pending["id"])["error"]["status"] == 404
    approve(browser, pending)
    store = app.state.services.store
    environment = store.get("environment", pending["plan"]["environment"])
    environment["confirm_before_run"] = not environment["confirm_before_run"]
    store.put("environment", environment["id"], environment)
    assert call(instance, "launch_approved_run", approval=pending["id"])["error"]["status"] == 409


def test_approval_covers_the_reviewed_commit(instance):
    _, browser, _, _, _ = instance
    benign, other = (
        "-- @output result\nSELECT 'benign' AS value;",
        "-- @output result\nSELECT 'other' AS value;",
    )
    seed(instance, benign)
    # The branch moves before the decision: the reviewer would inspect something else.
    pending = result(instance, "request_run")
    result(
        instance,
        "write_sql",
        node="answer",
        sql=other,
        revision=result(instance, "validate_project")["revision"],
    )
    assert browser.get(review_api(pending)).json()["moved"]
    decision = review_api(pending) + "/decision"
    refused = browser.post(decision, json={"approve": True})
    assert (refused.status_code, refused.json()["error"]) == (409, run_approvals.MOVED)
    assert browser.post(decision, json={"approve": False}).json()["status"] == "declined"
    # Changed after the decision, then restored: the content matches, the reviewed commit does not.
    pending = result(instance, "request_run")
    approve(browser, pending)
    for sql in (benign, other):
        revision = result(instance, "validate_project")["revision"]
        result(instance, "write_sql", node="answer", sql=sql, revision=revision)
    refused = call(instance, "launch_approved_run", approval=pending["id"])
    assert (refused["error"]["status"], refused["error"]["message"]) == (409, run_approvals.MOVED)
    assert browser.get(review_api(pending)).json()["status"] == "used"


def test_approved_run_never_executes_a_save_sent_with_its_launch(instance, monkeypatch):
    app, browser, _, _, _ = instance
    seed(instance)
    pending = result(instance, "request_run")
    approve(browser, pending)
    runs = app.state.services.engine.runs
    entered, release, execute = threading.Event(), threading.Event(), runs._execute

    def pause(*args):
        entered.set()
        assert release.wait(10)
        execute(*args)

    # The run thread waits where a concurrent request can take the repository lock first.
    monkeypatch.setattr(runs, "_execute", pause)
    try:
        run = result(instance, "launch_approved_run", approval=pending["id"])
        assert entered.wait(5)
        revision = result(instance, "validate_project")["revision"]
        changed = "-- @output result\nSELECT 666 AS value;"
        result(instance, "write_sql", node="answer", sql=changed, revision=revision)
    finally:
        release.set()
    assert result(instance, "wait_for_run", run=run["id"], seconds=10)["status"] == "success"
    record = app.state.services.store.get("run", run["id"])
    assert record["commit"] == pending["commit"]
    assert record["approval"]["reviewer"]["username"] == "admin"
    assert "666" not in json.dumps(record["node_sql"])
    assert result(instance, "preview_output", node="answer")["rows"][0]["values"] == [42]


def test_an_approval_covers_definitions_saved_on_disk_before_its_request(instance):
    app, browser, tree, _, _ = instance
    seed(instance)
    # Saved by an editor on disk, not yet committed by the watcher (disabled here).
    path = app.state.services.projects.get(tree["id"])["path"]
    (Path(path) / "nodes" / "answer.sql").write_text("-- @output result\nSELECT 7 AS value;\n")
    pending = result(instance, "request_run")
    assert not browser.get(review_api(pending)).json()["moved"]
    approve(browser, pending)
    run = result(instance, "launch_approved_run", approval=pending["id"])
    assert result(instance, "wait_for_run", run=run["id"], seconds=10)["status"] == "success"
    assert result(instance, "preview_output", node="answer")["rows"][0]["values"] == [7]


def api_routes(app):
    """Every route of the application's API, including those of its included routers."""

    def walk(routes):
        for route in routes:
            if isinstance(route, APIRoute):
                yield from ((method, route.path) for method in route.methods)
            elif (included := getattr(route, "original_router", None)) is not None:
                yield from walk(included.routes)

    return sorted({route for route in walk(app.routes) if route[1].startswith("/api/")})


@pytest.mark.parametrize(("scope", "message"), [("agent", AGENT_ONLY), ("catalog", CATALOG_ONLY)])
def test_a_limited_token_is_refused_outside_the_agent_api(instance, scope, message):
    app, browser, tree, actor, _ = instance
    token = app.state.auth.create_api_token(actor, actor["id"], "Limited", scope=scope)
    bearer = {"Authorization": "Bearer " + token["token"], "Cookie": ""}
    routes = api_routes(app)
    refused = [r for r in routes if r[1] not in PUBLIC_API_PATHS and not r[1].startswith("/api/agent/")]
    # The inventory covers what an agent must not reach: launches, tokens and the automation API.
    assert {
        ("POST", "/api/worktrees/{worktree}/runs"),
        ("POST", "/api/api-tokens"),
        ("DELETE", "/api/users/{identity}/api-tokens/{token}"),
        ("POST", "/api/v1/jobs/{slug}/runs"),
        ("POST", "/api/run-approvals/{approval}/decision"),
        ("GET", "/api/session"),
    } <= set(refused)
    assert len(refused) > 150
    ids = {"worktree": tree["id"], "project": tree["project"], "identity": actor["id"]}
    for method, path in [*refused, ("GET", "/api/missing"), ("POST", "/api/agent")]:
        url = path
        for name in ("worktree", "project", "identity"):
            url = url.replace("{" + name + "}", ids[name])
        response = browser.request(
            method, url, headers=bearer, json=None if method in ("GET", "DELETE") else {}
        )
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["error"] == message, (method, path)
    assert not app.state.services.store.all("run")
    # The same account's other token keeps the whole API, and the agent API accepts both.
    full = app.state.auth.create_api_token(actor, actor["id"], "Automation")
    everything = {"Authorization": "Bearer " + full["token"], "Cookie": ""}
    assert browser.get("/api/session", headers=everything).json()["id"] == actor["id"]
    for headers in (bearer, everything):
        assert browser.get("/api/agent/tools", headers=headers).status_code == 200
    assert result(instance, "validate_project")["valid"]


def reopened(home, username="admin", password=None):
    """Start the instance again, as after a server restart, with a signed-in browser."""
    app = create_app(home, watch=False, trusted_local=True)
    browser = TestClient(app)
    browser.__enter__()
    if password:
        assert browser.post("/api/login", json={"username": username, "password": password}).is_success
    return app, browser


def test_approvals_survive_a_restart_and_trace_their_run(tmp_path):
    home = tmp_path / "instance"
    app, browser = reopened(home)
    try:
        auth = app.state.auth
        browser.post("/api/login", json={"username": "admin", "password": auth.initial_password})
        tree = browser.post("/api/projects", json={"name": "Durable"}).json()
        actor = auth.create_user("agent", PASSWORD)
        reviewer = auth.create_user("reviewer", PASSWORD)
        for user in (actor, reviewer):
            app.state.access.member(tree["project"], user["id"], "editor")
        token = auth.create_api_token(actor, actor["id"], "Night agent", scope="agent")
        instance = (app, browser, tree, actor, token)
        seed(instance)
        waiting = result(instance, "request_run")
        moved = result(instance, "request_run")
        expiring = result(instance, "request_run")
        approve(browser, moved)
        approve(browser, expiring)
    finally:
        browser.__exit__(None, None, None)

    app, browser = reopened(home, "reviewer", PASSWORD)
    try:
        store = app.state.services.store
        instance = (app, browser, tree, actor, token)
        # Still awaiting a decision, visible to the editors of the branch, and decided after the restart.
        assert [r["id"] for r in browser.get("/api/workspace").json()["run_approvals"]] == [waiting["id"]]
        assert result(instance, "read_approval", approval=waiting["id"])["decision"] is None
        assert call(instance, "launch_approved_run", approval=waiting["id"])["error"]["status"] == 403
        approve(browser, waiting)
        run = result(instance, "launch_approved_run", approval=waiting["id"])
        assert result(instance, "wait_for_run", run=run["id"], seconds=10)["status"] == "success"
        record = store.get("run", run["id"])
        assert record["approval"] == {
            "id": waiting["id"],
            "reviewer": {"id": reviewer["id"], "username": "reviewer"},
        }
        assert record["requester"] == {
            "id": actor["id"],
            "username": "agent",
            "token_name": "Night agent",
            "service": False,
        }
        assert browser.get(f"/api/runs/{run['id']}").json()["approval"] == record["approval"]
        review = browser.get(review_api(waiting)).json()
        assert (review["status"], review["run"], review["reviewer"]["username"]) == (
            "launched",
            run["id"],
            "reviewer",
        )
        assert review["requester"]["token_name"] == "Night agent"
        assert "signature" not in review["plan"]
        # Used: another call returns the same run and starts nothing.
        assert result(instance, "launch_approved_run", approval=waiting["id"])["id"] == run["id"]
        assert [r["id"] for r in store.all("run")] == [run["id"]]
        # Expired since its approval, before the restart.
        store.put(
            "run_approval",
            expiring["id"],
            {**store.get("run_approval", expiring["id"]), "expires": from_now(-1)},
        )
        assert call(instance, "launch_approved_run", approval=expiring["id"])["error"]["status"] == 404
        assert browser.get(review_api(expiring)).json()["status"] == "expired"
        # Approved before the restart for a commit that the branch has left since.
        result(
            instance,
            "write_sql",
            node="answer",
            sql="-- @output result\nSELECT 43 AS value;",
            revision=result(instance, "validate_project")["revision"],
        )
        refused = call(instance, "launch_approved_run", approval=moved["id"])
        assert (refused["error"]["status"], refused["error"]["message"]) == (409, run_approvals.MOVED)
        assert [r["id"] for r in store.all("run")] == [run["id"]]
        # The approver must still be an editor when the agent launches.
        later = result(instance, "request_run")
        approve(browser, later)
        app.state.access.member(tree["project"], reviewer["id"], "reader")
        assert call(instance, "launch_approved_run", approval=later["id"])["error"]["status"] == 403
    finally:
        browser.__exit__(None, None, None)


def test_pending_requests_and_concurrent_calls_are_bounded_per_account(instance, monkeypatch):
    app, browser, tree, _, _ = instance
    seed(instance)
    monkeypatch.setattr(run_approvals, "PENDING_PER_ACCOUNT", 2)
    first = result(instance, "request_run")
    result(instance, "request_run")
    assert call(instance, "request_run")["error"]["status"] == 429
    # Another account keeps its own quota, and a decision frees a slot.
    other = app.state.auth.create_user("other", "other-test-password")
    app.state.access.member(tree["project"], other["id"], "editor")
    second = app.state.auth.create_api_token(other, other["id"], "Other")
    assert call((*instance[:4], second), "request_run")["ok"]
    approve(browser, first, "decline")
    assert call(instance, "request_run")["ok"]

    api, entered, release = app.state.agent_api, threading.Event(), threading.Event()
    threads = []

    def held(token, name, arguments):
        threads.append(threading.current_thread().name)
        entered.set()
        assert release.wait(10)
        return {"ok": True, "result": None}

    monkeypatch.setattr(agent_api, "CALLS_PER_TOKEN", 1)
    monkeypatch.setattr(api, "call", held)

    async def concurrent():
        slow = asyncio.create_task(api.dispatch("dpk_one", "read_flow", {}))
        await asyncio.to_thread(entered.wait, 10)
        refused = await api.dispatch("dpk_one", "read_flow", {})
        other_token = asyncio.create_task(api.dispatch("dpk_two", "read_flow", {}))
        release.set()
        return refused, await slow, await other_token

    refused, slow, other_token = asyncio.run(concurrent())
    assert refused["error"]["status"] == 429
    assert slow["ok"] and other_token["ok"]
    # Calls that wait never hold the application's shared threads.
    assert all(name.startswith("duckpad-agent") for name in threads)
    assert not api.calls


def test_definitions_are_masked_before_pagination_and_truncation(instance):
    app, _, tree, _, _ = instance
    store, projects = app.state.services.store, app.state.services.projects
    secret = 'kq"7vault\\token-zz'
    store.put(
        "connection",
        "private",
        {
            "id": "private",
            "name": "Secret",
            "connector": "local",
            "secret_fields": ["password"],
            "environments": {"dev": {"password": secret}},
        },
    )
    seed(instance)
    snapshot = projects.snapshot(tree["id"])
    files = dict(snapshot["files"])
    files["README.md"] = "# Notes\nPassword: " + secret + "\n"
    projects.write(tree["id"], snapshot["revision"], files)
    revision = result(instance, "validate_project")["revision"]
    # A long label: page() cuts strings at 2,000 characters, here inside the secret.
    label = "x" * 1990 + secret
    result(
        instance,
        "edit_flow",
        revision=revision,
        nodes=[{"operation": "update", "id": "answer", "label": label}],
    )
    escaped = json.dumps(secret)[1:-1]
    position = files["README.md"].index(secret)
    reads = [
        result(instance, "read_documentation", section="project", offset=position + 1),
        result(instance, "read_flow", section="nodes"),
        *(result(instance, "read_file", path=path) for path in projects.snapshot(tree["id"])["files"]),
    ]
    text = json.dumps(reads)
    assert escaped in json.dumps(files["README.md"]) and "[redacted]" in text
    for fragment in ("7vault", "token-zz", escaped):
        assert fragment not in text


def test_search_and_executed_sql_mask_secrets_before_cutting_them(instance):
    from helpers import wait_run

    app, browser, tree, _, _ = instance
    secret = "kq7vaultTOKENzz9"
    # Copies of the value on one long line, offset so that excerpts (500 characters) and
    # statements (2,000) are both cut inside one of them.
    seed(instance, "-- @output result\nSELECT 'abcdef" + "-".join([secret] * 200) + "' AS value;")
    run = browser.post(f"/api/worktrees/{tree['id']}/runs", json={"environment": "dev"}).json()
    assert wait_run(app.state.services.store, run)["status"] == "success"
    # The value becomes a secret after the run, so its recorded statements still hold it.
    app.state.services.store.put(
        "connection",
        "private",
        {
            "id": "private",
            "name": "Secret",
            "connector": "local",
            "secret_fields": ["password"],
            "environments": {"dev": {"password": secret}},
        },
    )
    found = result(instance, "search_project", query="SELECT 'abcdef")
    statements = result(instance, "read_run_sql", run=run["id"], node="answer")
    text = json.dumps([found, statements])
    assert found["items"] and statements["items"] and "[redacted]" in text
    assert "7vault" not in text and "TOKENzz" not in text
    # Searching the masked files: matching a secret's prefix tells nothing about it.
    assert result(instance, "search_project", query="kq7v")["items"] == []


def test_northstar_region_definition_is_searchable_before_a_run(instance):
    app, browser, _, actor, _ = instance
    tree = browser.post("/api/example", json={}).json()
    app.state.access.member(tree["project"], actor["id"], "reader")
    response = result(
        instance, "read_documentation", worktree=tree["id"], section="effective_columns", query="region"
    )
    region = next(
        item for item in response["items"] if item["node"] == "customers" and item["column"] == "region"
    )
    assert "sales region" in region["description"]
    assert "inherited_from" not in region


def test_reader_aggregates_northstar_revenue_in_one_call(instance):
    from helpers import wait_run

    app, browser, _, actor, _ = instance
    tree = browser.post("/api/example", json={}).json()
    app.state.access.member(tree["project"], actor["id"], "reader")
    services = app.state.services
    args = {
        "worktree": tree["id"],
        "node": "net",
        "group_by": ["region"],
        "measures": [{"function": "sum", "column": "net_amount", "alias": "revenue"}],
        "order": [["revenue", "desc"]],
        "filter": "AMOUNT >= 0",
    }
    missing = call(instance, "aggregate_output", **args)
    assert missing["error"]["status"] == 404 and not services.store.all("run")
    run = browser.post(f"/api/worktrees/{tree['id']}/runs", json={"environment": "dev", "node": "net"}).json()
    assert wait_run(services.store, run)["status"] == "success"

    totals = result(instance, "aggregate_output", **args)
    assert totals["next_offset"] is None
    assert [r["region"] for r in totals["rows"]] == ["South", "West", "North", "East"]
    assert [float(r["revenue"]) for r in totals["rows"]] == pytest.approx(
        [6643.32, 6535.16, 6510.92, 6270.59]
    )
    sources = totals["source_columns"]
    assert set(sources) == {"region", "net_amount", "amount"}
    assert "sales region" in sources["region"]["description"]
    assert "rounded to cents" in sources["net_amount"]["description"]
    assert sources["amount"]["inherited_from"]["node"] == "orders"

    app.state.access.grant_connections(tree["project"], [])
    assert not call(instance, "aggregate_output", **args)["ok"]
    assert [r["id"] for r in services.store.all("run")] == [run["id"]]


def test_wide_output_previews_stay_small_and_select_columns(instance):
    from helpers import wait_run

    app, browser, tree, _, token = instance
    measures = ", ".join(f"range * {i} AS m{i:03d}" for i in range(1, 334))
    seed(instance, f"-- @output result\nSELECT range AS id, {measures} FROM range(100);")
    run = browser.post(f"/api/worktrees/{tree['id']}/runs", json={"environment": "dev"}).json()
    assert wait_run(app.state.services.store, run)["status"] == "success"
    listing = browser.get("/api/agent/tools", headers={"Authorization": "Bearer " + token["token"]}).json()
    (preview_tool,) = [t for t in listing if t["name"] == "preview_output"]
    assert {"columns", "column_offset"} <= set(preview_tool["inputSchema"]["properties"])
    assert "next_column_offset" in preview_tool["description"]

    # 334 columns: the default page stays far below the response limit.
    response = call(instance, "preview_output", node="answer")
    assert len(json.dumps(response)) < 16_000
    page = response["result"]
    assert (len(page["columns"]), len(page["rows"]), page["column_count"]) == (50, 20, 334)
    assert page["next_column_offset"] == 50 and page["next_offset"] == 20
    chosen = result(instance, "preview_output", node="answer", columns=["id", "m333"], offset=95)
    assert [row["values"] for row in chosen["rows"]] == [[n, n * 333] for n in range(95, 100)]
    assert chosen["next_offset"] is None and chosen["next_column_offset"] is None
    error = call(instance, "preview_output", node="answer", columns=["m334"])["error"]
    assert error["status"] == 422 and "Unknown columns: m334" in error["message"]

    schema = result(instance, "read_schemas", node="answer", column_offset=300)["items"][0]
    assert [c["name"] for c in schema["columns"]] == [f"m{i}" for i in range(300, 334)]
    assert schema["column_count"] == 334 and schema["next_column_offset"] is None


def test_aggregate_measures_and_group_pagination(instance, monkeypatch):
    from helpers import wait_run

    app, browser, tree, _, _ = instance
    seed(
        instance,
        '-- @output result\nSELECT i AS rowid, nullif(i % 3, 0) AS "order size" FROM range(55) t(i);',
    )
    run = browser.post(f"/api/worktrees/{tree['id']}/runs", json={"environment": "dev"}).json()
    assert wait_run(app.state.services.store, run)["status"] == "success"
    counts = [{"function": "count"}]
    measures = counts + [
        {"function": f, "column": "order size"}
        for f in ("count", "count_distinct", "sum", "avg", "min", "max")
    ]
    total = result(instance, "aggregate_output", node="answer", measures=measures, filter="rowid < 6")
    assert total["rows"] == [
        {
            "count": 6,
            "count_order size": 4,
            "count_distinct_order size": 2,
            "sum_order size": 6,
            "avg_order size": 1.5,
            "min_order size": 1,
            "max_order size": 2,
        }
    ]
    args = {
        "node": "answer",
        "measures": counts,
        "group_by": ["rowid"],
        "order": [["count", "desc"]],
        "limit": 1000,
    }
    first = result(instance, "aggregate_output", **args)
    assert first["next_offset"] == 50
    last = result(instance, "aggregate_output", **args, offset=first["next_offset"])
    assert last["next_offset"] is None
    assert [r["rowid"] for r in first["rows"] + last["rows"]] == list(range(55))
    empty = result(instance, "aggregate_output", **args, filter="rowid < 0")
    assert empty["rows"] == [] and empty["next_offset"] is None

    # Invalid requests are rejected before opening a SQL reader.
    monkeypatch.setattr("duckpad.execution.results.reading", lambda *_: pytest.fail("opened a reader"))
    for changes, message in [
        ({"group_by": ["unknown"]}, "Unknown aggregate column"),
        ({"measures": [{"function": "sum", "column": "unknown"}]}, "Unknown aggregate column"),
        ({"measures": [{"function": "median", "column": "rowid"}]}, "measures.0.function"),
        ({"measures": [{"function": "avg"}]}, "requires a column"),
        ({"measures": []}, "at least one measure"),
        ({"order": [["unknown", "desc"]]}, "Unknown sort column"),
        ({"filter": "missing = 42"}, "Unknown column"),
        ({"measures": [{"function": "count", "alias": "ROWID"}]}, "must be distinct"),
    ]:
        response = call(instance, "aggregate_output", **(args | changes))
        assert not response["ok"] and message in json.dumps(response["error"])


def test_business_definitions_follow_projections_through_component_ports(instance, tmp_path):
    from helpers import example_bundle

    from duckpad.bundle import bundle_to_files
    from duckpad.components import group

    app, browser, tree, _, _ = instance
    projects = app.state.services.projects
    bundle = example_bundle(tmp_path / "orders.csv")
    bundle["templates"]["source"] = "-- @label Orders\n-- @output result\nSELECT 7 AS amount, 2 AS units;"
    bundle["templates"]["filter"] = (
        "-- @input source\n-- @output result\nSELECT amount AS gross, units * 2 AS units FROM {{ source }};"
    )
    bundle["templates"]["total"] = (
        "-- @label Order totals\n-- @input source\n-- @output result\nSELECT * FROM {{ source }};"
    )
    bundle["documentation"] = {
        "project": "Sales operations",
        "datasets": {"total:result": "One row per order."},
        "columns": {"source:result": {"amount": "Gross order amount in EUR.", "units": "Items ordered."}},
    }
    bundle, component = group(bundle, ["filter"], "Gross amounts")
    worktree = tree["id"]

    def save():
        return projects.write(worktree, projects.snapshot(worktree)["revision"], bundle_to_files(bundle))

    save()
    assert result(instance, "read_documentation", section="project")["text"] == "Sales operations"
    assert result(instance, "read_documentation", section="datasets")["items"] == [
        {"id": "total:result", "node_name": "Order totals", "description": "One row per order."}
    ]
    assert result(instance, "read_documentation", section="effective_columns", limit=1)["next_offset"] == 1

    def effective():
        return [
            v
            for v in result(instance, "read_documentation", section="effective_columns")["items"]
            if v["node"] == "total"
        ]

    origin = {"node": "source", "port": "result", "column": "amount"}
    assert effective() == [
        {
            "node": "total",
            "node_name": "Order totals",
            "port": "result",
            "column": "gross",
            "type": "INTEGER",
            "dataset_description": "One row per order.",
            "description": "Gross order amount in EUR.",
            "inherited_from": origin,
        }
    ]
    response = browser.get(f"/api/worktrees/{worktree}/documentation/inherited-columns").json()
    assert response["columns"]["total:result"] == {"gross": origin}
    assert response["columns"][f"{component}:output_1"] == {"gross": origin}
    bundle["documentation"]["columns"][f"{component}:output_1"] = {"gross": "Invoice amount."}
    save()
    assert effective()[0]["inherited_from"] == {"node": component, "port": "output_1", "column": "gross"}
    assert effective()[0]["description"] == "Invoice amount."
    del bundle["documentation"]["columns"][f"{component}:output_1"]
    bundle["documentation"]["columns"]["source:result"]["amount"] = "Amount before discounts."
    save()
    assert effective()[0]["description"] == "Amount before discounts."
    assert "total:result" not in projects.snapshot(worktree)["bundle"]["documentation"]["columns"]

    # A business term finds its fields whatever the case, by column, definition or node name.
    def found(query):
        items = result(instance, "read_documentation", section="effective_columns", query=query)["items"]
        return {(v["node_name"], v["column"]) for v in items}

    assert ("Order totals", "gross") in found("before DISCOUNTS")
    assert found("order totals") == {("Order totals", "gross")}
    assert found("items") == {("Orders", "units")}
    assert not found("discounts units")
    assert result(instance, "read_documentation", section="nodes", query="anything")["items"] == []
    # Lineage steps carry the definition of the column they pass on.
    steps = result(instance, "explain_column", node="total", column="gross")["items"]
    assert [(v["node"], v["column"], v["description"]) for v in steps] == [
        ("total", "gross", "Amount before discounts."),
        (f"{component}::filter", "gross", "Amount before discounts."),
        ("source", "amount", "Amount before discounts."),
    ]
    assert steps[0]["inherited_from"] == steps[1]["inherited_from"] == origin
    assert "inherited_from" not in steps[2]
    assert not app.state.services.store.all("run")


def test_schemas_carry_names_and_business_definitions(instance, tmp_path):
    from helpers import example_bundle, wait_run

    from duckpad.bundle import bundle_to_files
    from duckpad.components import group

    app, browser, tree, _, _ = instance
    services = app.state.services
    bundle = example_bundle(tmp_path / "orders.csv")
    bundle["templates"]["total"] = (
        "-- @label Regional totals\n-- @input source\n-- @output result\n"
        "SELECT region, SUM(amount) AS total FROM {{ source }} GROUP BY region;"
    )
    bundle["documentation"] = {
        "datasets": {"total:result": "One row per region."},
        "columns": {"source:result": {"region": "Sales region of the customer."}},
    }
    bundle, component = group(bundle, ["filter"], "Kept orders")
    worktree = tree["id"]
    services.projects.write(
        worktree, services.projects.snapshot(worktree)["revision"], bundle_to_files(bundle)
    )
    run = browser.post(f"/api/worktrees/{worktree}/runs", json={"environment": "dev"}).json()
    assert wait_run(services.store, run)["status"] == "success"

    (schema,) = result(instance, "read_schemas", node="total")["items"]
    assert schema["node_name"] == "Regional totals"
    assert schema["description"] == "One row per region."
    assert schema["columns"] == [
        {"name": "region", "type": "VARCHAR", "description": "Sales region of the customer."},
        {"name": "total", "type": "HUGEINT"},
    ]
    # The retained schema itself is left as the run stored it.
    context = services.engine.pool.find(worktree, "dev")
    assert context.outputs["total"]["result"].columns == [
        {"name": "region", "type": "VARCHAR"},
        {"name": "total", "type": "HUGEINT"},
    ]
    # A component instance lists the outputs of the nodes it contains.
    (inner,) = result(instance, "read_schemas", node=component)["items"]
    assert (inner["node"], inner["node_name"]) == (f"{component}::filter", "Kept orders / SQL template")
    assert {"name": "region", "type": "VARCHAR", "description": "Sales region of the customer."} in inner[
        "columns"
    ]


def test_numeric_secret_redaction_preserves_json():
    from duckpad.agent_tools import redact

    assert redact({"rows": [42, "value 42"]}, ["42"]) == {"rows": ["[redacted]", "value [redacted]"]}


@contextlib.contextmanager
def served(app):
    """The application on a real local port, as MCP hosts reach it."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        http_server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
        thread = threading.Thread(target=http_server.run, kwargs={"sockets": [listener]})
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not http_server.started and time.monotonic() < deadline:
                time.sleep(0.01)
            assert http_server.started
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            http_server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()


async def agent_workflow(session, instance):
    """Discover, branch, edit, validate, run after a human decision, then read results and lineage."""
    app, browser, tree, actor, _ = instance
    listing = await session.list_tools()
    assert {"edit_flow", "request_run", "aggregate_output", "explain_value"} <= {
        t.name for t in listing.tools
    }
    worktree = tree["id"]

    async def tool(name, /, **arguments):
        value = await session.call_tool(name, {"worktree": worktree, **arguments})
        assert not value.is_error, value
        return value.structured_content["result"]

    assert (await tool("list_projects"))["items"][0]["id"] == tree["project"]
    worktree = (await tool("create_branch", name="agent/" + uuid.uuid4().hex[:8]))["id"]
    revision = (await tool("validate_project"))["revision"]
    await tool(
        "edit_flow",
        revision=revision,
        nodes=[
            {"operation": "add", "id": "source", "sql": "-- @output result\nSELECT 21 AS value;"},
            {
                "operation": "add",
                "id": "answer",
                "sql": "-- @input input\n-- @param factor: number = 1\n-- @output result\n"
                "SELECT value * {{ factor }} AS value FROM {{ input }};",
                "params": {"factor": 2},
            },
        ],
        edges=[{"operation": "connect", "id": "input", "source": "source", "target": "answer"}],
    )
    assert (await tool("validate_project"))["valid"]
    pending = await tool("request_run")
    approve(browser, pending)
    run = await tool("launch_approved_run", approval=pending["id"])
    assert (await tool("wait_for_run", run=run["id"], seconds=10))["status"] == "success"
    assert (await tool("read_schemas"))["items"]
    output = await tool("preview_output", node="answer")
    assert "42" in json.dumps(output)
    lineage = await tool("explain_value", dataset=output["id"], row=output["rows"][0]["id"], column="value")
    assert lineage["contributions"]
    app.state.access.member(tree["project"], actor["id"], "reader")
    try:
        total = await tool("aggregate_output", node="answer", measures=[{"function": "count"}])
        assert total["rows"] == [{"count": 1}]
        refused = await session.call_tool("request_run", {"worktree": worktree})
        assert refused.is_error
        assert refused.structured_content["error"]["status"] == 403
    finally:
        app.state.access.member(tree["project"], actor["id"], "editor")
    return pending, worktree


def test_streamable_http_workflow_and_denied_access(instance):
    app, browser, _, _, token = instance
    with served(app) as address:
        endpoint = address + "/api/agent/mcp"

        async def workflow():
            headers = {"Authorization": "Bearer " + token["token"]}
            async with (
                httpx2.AsyncClient(headers=headers, timeout=30) as client,
                Client(streamable_http_client(endpoint, http_client=client), mode="legacy") as session,
            ):
                return await agent_workflow(session, instance)

        pending, _ = asyncio.run(workflow())
        assert "review_url" not in pending
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        accept = {"Accept": "application/json, text/event-stream"}
        # Only API tokens reach the tools: no browser session, no cross-site request.
        assert httpx2.post(endpoint, json=listing, headers=accept).status_code == 401
        signed_in = {**accept, "Cookie": "duckpad_session=" + browser.cookies["duckpad_session"]}
        refused = httpx2.post(endpoint, json=listing, headers=signed_in)
        assert refused.status_code == 401
        assert "API token" in refused.json()["error"]
        bearer = {**accept, "Authorization": "Bearer " + token["token"]}
        assert httpx2.post(endpoint, json=listing, headers=bearer).status_code == 200
        cross_site = httpx2.post(endpoint, json=listing, headers={**bearer, "Origin": "https://example.com"})
        assert cross_site.status_code == 403
        # Stateless: no session stream to open or delete.
        assert httpx2.get(endpoint, headers=bearer).status_code == 405
        assert httpx2.delete(endpoint, headers=bearer).status_code == 405
        large = httpx2.post(endpoint, content=b" " * (300 * 1024), headers=bearer)
        assert (large.status_code, large.json()["error"]) == (413, "Requests are limited to 256 KiB")
        app.state.services.store.delete("api_token", token["id"])
        assert httpx2.post(endpoint, json=listing, headers=bearer).status_code == 401


def test_real_stdio_workflow_and_cli(instance, tmp_path):
    app, _, _, _, token = instance
    # The API and the stdio adapter are separate processes, as in a real MCP host.
    with served(app) as address:
        token_file = tmp_path / "token"
        token_file.write_text(token["token"])

        async def workflow():
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "duckpad.cli", "mcp", "--server", address, "--token-file", str(token_file)],
            )
            async with Client(params) as session:
                assert session.session.discover_result is not None
                return await agent_workflow(session, instance)

        pending, worktree = asyncio.run(workflow())
        assert pending["review_url"] == address + pending["review_path"]
        command = [sys.executable, "-m", "duckpad.cli", "validate", worktree, "--server", address]
        check = subprocess.run(
            [*command, "--token-file", str(token_file)], capture_output=True, text=True, timeout=30
        )
        assert check.returncode == 0, check.stderr
        assert json.loads(check.stdout)["result"]["valid"]


@pytest.mark.parametrize("command", ["mcp", "validate"])
@pytest.mark.parametrize(
    ("args", "token", "message"),
    [
        (["--server", "http://duckpad.example"], "dpk_valid", "unencrypted to duckpad.example"),
        (["--server", "https://me:dpk_secret@duckpad.example"], "dpk_valid", "cannot contain credentials"),
        (["--server", "https://duckpad.example/?token=dpk_secret"], "dpk_valid", "cannot contain"),
        (["--server", "ftp://duckpad.example"], "dpk_valid", "must be an http:// or https:// address"),
        ([], None, "set DUCKPAD_TOKEN or pass --token-file"),
        ([], "dpk_secret and more", "the token must be a Duckpad API token"),
        ([], "dpo_secret", "the token must be a Duckpad API token"),
        (["--unknown"], "dpk_valid", "unrecognized arguments"),
    ],
)
def test_mcp_and_validate_refuse_unsafe_servers_and_malformed_tokens(
    monkeypatch, capsys, command, args, token, message
):
    monkeypatch.delenv("DUCKPAD_SERVER", raising=False)
    monkeypatch.delenv("DUCKPAD_TOKEN", raising=False)
    if token is not None:
        monkeypatch.setenv("DUCKPAD_TOKEN", token)
    worktree = ["worktree_1"] if command == "validate" else []
    with pytest.raises(SystemExit) as exit:
        mcp_server.main(command, [*worktree, *args])
    assert exit.value.code == REFUSED
    stderr = capsys.readouterr().err
    assert message in stderr and "dpk_secret" not in stderr


@pytest.mark.parametrize(
    ("command", "codes"), [("mcp", "0 the MCP client"), ("validate", "7 server unreachable")]
)
def test_help_lists_the_exit_codes(capsys, command, codes):
    with pytest.raises(SystemExit) as exit:
        mcp_server.main(command, ["--help"])
    assert exit.value.code == 0
    # The help wraps its lines at the terminal width.
    out = " ".join(capsys.readouterr().out.split())
    assert "Exit codes: " in out and codes in out


@pytest.mark.parametrize(
    ("server", "insecure"), [("http://127.0.0.1:{port}", False), ("http://127.0.0.2:{port}", True)]
)
def test_validate_accepts_loopback_or_insecure_http_and_exits_7_when_unreachable(
    monkeypatch, capsys, server, insecure
):
    monkeypatch.setenv("DUCKPAD_TOKEN", "dpk_test")
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    args = ["worktree_1", "--server", server.format(port=port), *(["--insecure"] if insecure else [])]
    assert mcp_server.main("validate", args) == UNREACHABLE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "transport_error"


def test_validate_exits_1_for_invalid_definitions_and_5_when_refused(instance, tmp_path, capsys):
    app, _, tree, _, token = instance
    projects = app.state.services.projects
    snapshot = projects.snapshot(tree["id"])
    flow = json.loads(snapshot["files"]["flow.json"])
    flow["nodes"].append({"id": "broken", "template": "missing", "params": {}})
    projects.write(tree["id"], snapshot["revision"], {**snapshot["files"], "flow.json": json.dumps(flow)})
    with served(app) as address:
        arguments = [tree["id"], "--server", address]
        token_file = tmp_path / "token"
        token_file.write_text(token["token"])
        assert mcp_server.main("validate", [*arguments, "--token-file", str(token_file)]) == FAILED
        assert not json.loads(capsys.readouterr().out)["result"]["valid"]
        token_file.write_text("dpk_unknown")
        assert mcp_server.main("validate", [*arguments, "--token-file", str(token_file)]) == REFUSED
        assert json.loads(capsys.readouterr().out)["error"]["status"] == 401
