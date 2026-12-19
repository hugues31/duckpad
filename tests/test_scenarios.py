"""Scenarios: ordered Job steps, schedules, webhooks, admission, cancellation and notifications."""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from helpers import join_run, wait_until

from duckpad import scenarios as scenarios_module
from duckpad.app import create_app
from duckpad.notifications import host
from duckpad.schedules import Schedule
from duckpad.util import Problem

PARIS = ZoneInfo("Europe/Paris")
FLOW = {
    "name": "Scenarios",
    "nodes": [{"id": "value", "template": "value", "params": {"amount": {"$var": "amount"}}}],
    "edges": [],
}
TEMPLATE = "-- @param amount: number = 0\n-- @output result\nSELECT {{ amount }} AS amount;"


def at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


def test_schedules_follow_daylight_saving_rules_and_cron_fields():
    daily = Schedule.parse("30 2 * * *", "Europe/Paris")
    # 02:30 does not exist on 29 March: the occurrence runs once, when the gap ends at 03:00.
    first = daily.next_after(at("2026-03-28T12:00:00+00:00"))
    assert first.astimezone(PARIS).isoformat() == "2026-03-29T03:00:00+02:00"
    assert daily.next_after(first).astimezone(PARIS).isoformat() == "2026-03-30T02:30:00+02:00"
    # 02:30 happens twice on 25 October: only its first occurrence runs.
    autumn = daily.next_after(at("2026-10-24T12:00:00+00:00"))
    assert autumn.astimezone(PARIS).isoformat() == "2026-10-25T02:30:00+02:00"
    assert daily.next_after(autumn).astimezone(PARIS).isoformat() == "2026-10-26T02:30:00+01:00"
    half_hours = Schedule.parse("*/30 1-3 * * *", "Europe/Paris")
    spring = half_hours.between(at("2026-03-29T00:00:00+01:00"), at("2026-03-29T04:00:00+02:00"))
    assert [item.astimezone(PARIS).strftime("%H:%M") for item in spring] == [
        "01:00",
        "01:30",
        "03:00",
        "03:30",
    ]
    fall = half_hours.between(at("2026-10-25T00:00:00+02:00"), at("2026-10-25T04:00:00+01:00"))
    assert [item.astimezone(PARIS).strftime("%H:%M%z") for item in fall] == [
        "01:00+0200",
        "01:30+0200",
        "02:00+0200",
        "02:30+0200",
        "03:00+0100",
        "03:30+0100",
    ]
    # Restricted day of month and day of week match either, as in Vixie cron.
    either = Schedule.parse("0 9 13 * fri", "UTC")
    days = [
        item.day for item in either.between(at("2026-11-01T00:00:00+00:00"), at("2026-12-01T00:00:00+00:00"))
    ]
    assert days == [6, 13, 20, 27]
    weekdays = Schedule.parse("0 9 * jan-mar mon-fri", "America/New_York")
    assert weekdays.next_after(at("2026-11-17T00:00:00+00:00")).isoformat() == "2027-01-01T14:00:00+00:00"
    assert Schedule.parse("@weekly", "UTC").next_after(at("2026-11-17T00:00:00+00:00")).day == 22
    leap = Schedule.parse("0 0 29 2 *", "UTC").next_after(at("2026-11-17T00:00:00+00:00"))
    assert leap.isoformat() == "2028-02-29T00:00:00+00:00"
    for expression, message in (
        ("", "Enter a cron expression"),
        ("* * * *", "five fields"),
        ("60 * * * *", "minute field accepts 0 to 59"),
        ("*/0 * * * *", "Invalid minute step"),
        ("5-1 * * * *", "Invalid minute range"),
        ("0 0 31 2 *", "never occurs"),
        ("0 0 * * funday", "Invalid day of week value"),
        # Digits that int() refuses.
        ("² * * * *", "Invalid minute value"),
        ("*/² * * * *", "Invalid minute step"),
    ):
        with pytest.raises(Problem, match=message):
            Schedule.parse(expression, "UTC")
    for zone in ("Mars/Olympus", "../etc/passwd", ""):
        with pytest.raises(Problem, match="Unknown time zone"):
            Schedule.parse("@daily", zone)


@pytest.fixture
def instance(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        yield setup(app, client)


def setup(app, client):
    auth, services = app.state.auth, app.state.services
    users = {}
    for role in ("owner", "reader", "operator", "editor", "outsider"):
        user = auth.create_user(role, "scenario-test-password")
        token = auth.create_api_token(user, user["id"], "Tests")["token"]
        users[role] = (user, {"authorization": "Bearer " + token})
    token = auth.login("admin", auth.initial_password)
    users["admin"] = (auth.check(token), {"authorization": "Bearer " + token})
    tree = client.post("/api/projects", headers=users["owner"][1], json={"name": "Scenarios"}).json()
    for role in ("reader", "operator", "editor"):
        app.state.access.member(tree["project"], users[role][0]["id"], role)
    projects = services.projects

    def version(tag, sql):
        snapshot = projects.snapshot(tree["id"])
        files = {
            **snapshot["files"],
            "flow.json": json.dumps({"id": tree["project"], **FLOW}),
            "templates/value.sql": sql,
            "variables.json": json.dumps({"amount": {"type": "number", "default": 1}}),
        }
        snapshot = projects.write(tree["id"], snapshot["revision"], files)
        projects.versioning.create_tag(tree["id"], tag, snapshot["commit"], "Accepted")

    version("v1", TEMPLATE)
    version("broken", "-- @param amount: number = 0\n-- @output result\nSELECT error('boom') AS amount;")

    def call(method, path, data=None, actor="owner", headers=None):
        return client.request(
            method, "/api" + path, headers={**users[actor][1], **(headers or {})}, json=data
        )

    for slug, ref, environment in (
        ("load", "v1", "dev"),
        ("report", "v1", "dev"),
        ("broken", "broken", "dev"),
    ):
        response = call(
            "POST",
            f"/projects/{tree['project']}/jobs",
            {
                "slug": slug,
                "name": slug.title(),
                "environment": environment,
                "target": {"kind": "tag", "ref": ref},
            },
        )
        assert response.status_code == 201, response.text
    return app, tree, call, users


def create(instance, slug="nightly", steps=("load",), **changes):
    _, tree, call, _ = instance
    response = call(
        "POST",
        f"/projects/{tree['project']}/scenarios",
        {
            "slug": slug,
            "name": slug.title(),
            "steps": [step if isinstance(step, dict) else {"job": step} for step in steps],
            **changes,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def finished(app, run_id, timeout=30):
    store = app.state.services.store
    wait_until(
        lambda: store.get("scenario_run", run_id)["status"] not in ("running", "canceling"),
        timeout,
        "Scenario run did not finish",
    )
    return store.get("scenario_run", run_id)


def history(call, slug):
    return call("GET", f"/scenarios/{slug}/runs").json()


def test_manual_runs_execute_steps_in_order_with_typed_launch_values(instance):
    app, tree, call, _ = instance
    store = app.state.services.store
    scenario = create(instance, steps=("load", "report"), parameters=["amount"], description="Two steps")
    assert [step["name"] for step in scenario["steps"]] == ["Load", "Report"]
    assert scenario["parameters"] == [{"name": "amount", "type": "number"}]
    assert call("GET", f"/projects/{tree['project']}/scenarios", actor="reader").status_code == 200
    assert call("GET", "/scenarios/nightly", actor="outsider").status_code == 404
    assert call("POST", "/scenarios/nightly/runs", {}, actor="reader").status_code == 403
    for invalid in ({"amount": "five"}, {"other": 1}):
        response = call("POST", "/scenarios/nightly/runs", {"parameters": invalid}, actor="operator")
        assert response.status_code == 422, response.text
    response = call("POST", "/scenarios/nightly/runs", {"parameters": {"amount": 5}}, actor="operator")
    assert response.status_code == 202, response.text
    run = finished(app, response.json()["id"])
    assert run["status"] == "success", run
    assert [step["status"] for step in run["steps"]] == ["success", "success"]
    assert run["trigger"] == {"source": "manual"} and run["requester"]["username"] == "operator"
    assert run["parameters"] == {"amount": 5}
    first, second = (store.get("run", step["run"]) for step in run["steps"])
    assert first["finished"] <= second["started"]
    assert first["job"]["scenario"] == {"slug": "nightly", "name": "Nightly", "run": run["id"]}
    assert first["external_trigger"] == {"source": "scenario", "reference": f"nightly/{run['id']}"}
    assert first["launch_values"] == {"amount": 5}
    assert first["variables"]["amount"] == {"type": "number", "value": 5, "source": "launch"}
    assert first["requester"]["username"] == "operator"
    assert [item["id"] for item in history(call, "nightly")] == [run["id"]]
    assert call("GET", "/scenarios/nightly", actor="reader").json()["last_run"]["id"] == run["id"]
    # A launch value never changes the version: the Job alone still uses variables.json.
    plain = join_run(store, call("POST", "/jobs/load/runs", {}, actor="operator").json()["id"])
    assert plain["variables"]["amount"]["value"] == 1 and "launch_values" not in plain


def test_definitions_are_validated_and_only_administrators_change_them(instance):
    _, tree, call, _ = instance
    path = f"/projects/{tree['project']}/scenarios"
    base = {"slug": "checks", "name": "Checks", "steps": [{"job": "load"}]}
    assert call("POST", path, base, actor="editor").status_code == 403
    for changes, message in (
        ({"steps": []}, "Invalid request"),
        ({"steps": [{"job": "missing"}]}, "Step 1: choose a Job of this project"),
        ({"steps": [{"job": "load", "run_if": "sometimes"}]}, "Invalid request"),
        ({"parameters": ["missing"]}, "missing is not a variable"),
        ({"schedules": [{"cron": "0 25 * * *"}]}, "Schedule 1: The hour field accepts 0 to 23"),
        ({"schedules": [{"cron": "@daily", "timezone": "Nowhere/City"}]}, "Unknown time zone"),
        ({"notifications": [{"destination": "dst_missing"}]}, "notification destination"),
        ({"slug": "Bad Slug"}, "Invalid request"),
    ):
        response = call("POST", path, {**base, **changes})
        assert response.status_code == 422, (changes, response.text)
        assert message in response.json()["error"], response.json()
    scenario = create(instance, "checks", schedules=[{"cron": "0 2 * * *", "timezone": "Europe/Paris"}])
    assert call("POST", path, base).status_code == 409
    assert at(scenario["schedules"][0]["next"]) > datetime.now(UTC)
    preview = call("GET", "/schedule-preview?cron=0+2+*+*+*&timezone=Europe/Paris", actor="reader").json()
    assert preview["next"][0] == scenario["schedules"][0]["next"] and len(preview["next"]) == 3
    assert call("GET", "/schedule-preview?cron=0+0+31+2+*").status_code == 422
    edit = {**base, "name": "Renamed", "revision": scenario["revision"]}
    edit.pop("slug")
    assert call("PATCH", "/scenarios/checks", edit, actor="operator").status_code == 403
    assert call("PATCH", "/scenarios/checks", edit).json()["name"] == "Renamed"
    assert call("PATCH", "/scenarios/checks", edit).status_code == 409
    # A Job a scenario runs is not deleted from under it.
    response = call("DELETE", "/jobs/load")
    assert response.status_code == 409 and response.json()["detail"]["scenarios"] == ["Renamed"]
    assert call("GET", "/jobs/load/variables", actor="reader").json() == {
        "amount": {"type": "number", "description": ""}
    }
    assert call("DELETE", "/scenarios/checks").status_code == 200
    assert call("DELETE", "/jobs/load").status_code == 200


def test_step_conditions_and_overall_outcome(instance):
    app, _, call, _ = instance
    create(
        instance,
        steps=(
            "broken",
            {"job": "load", "run_if": "success"},
            {"job": "report", "run_if": "failure"},
            {"job": "load", "run_if": "always"},
        ),
    )
    run = finished(app, call("POST", "/scenarios/nightly/runs", {}, actor="operator").json()["id"])
    assert [step["status"] for step in run["steps"]] == ["failed", "skipped", "success", "success"]
    assert run["status"] == "failed"
    assert "boom" in run["steps"][0]["error"]
    create(instance, "clean", steps=("load", {"job": "broken", "run_if": "failure"}))
    run = finished(app, call("POST", "/scenarios/clean/runs", {}, actor="operator").json()["id"])
    assert [step["status"] for step in run["steps"]] == ["success", "skipped"]
    assert run["status"] == "success"


@pytest.fixture
def held(instance, monkeypatch):
    """Hold Job executions until released."""
    app = instance[0]
    runs = app.state.services.engine.runs
    release = threading.Event()
    original = runs._execute

    def execute(*args):
        assert release.wait(20)
        original(*args)

    monkeypatch.setattr(runs, "_execute", execute)
    yield release
    release.set()


def webhook(call, slug, delivery, parameters=None, actor="operator"):
    return call(
        "POST",
        f"/v1/scenarios/{slug}/webhook",
        {"parameters": parameters or {}},
        actor=actor,
        headers={"Webhook-Id": delivery} if delivery else None,
    )


def test_busy_and_disabled_triggers_are_refused_visibly_without_queuing(instance, held):
    app, _, call, _ = instance
    store = app.state.services.store
    create(instance, webhook=True)
    job_run = call("POST", "/jobs/load/runs", {}, actor="operator").json()
    response = call("POST", "/scenarios/nightly/runs", {}, actor="operator")
    assert response.status_code == 409 and response.json()["detail"] == {
        "code": "job_busy",
        "run": job_run["id"],
    }
    # A person sees the refusal; it is not recorded.
    assert history(call, "nightly") == []
    response = webhook(call, "nightly", "delivery-1")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "job_busy"
    [rejected] = history(call, "nightly")
    assert rejected["status"] == "rejected" and rejected["detail"]["run"] == job_run["id"]
    assert rejected["trigger"] == {"source": "webhook", "delivery": "delivery-1"}
    assert rejected["requester"]["username"] == "operator" and rejected["steps"] == []
    held.set()
    assert join_run(store, job_run["id"])["status"] == "success"
    # A refused delivery left no run: the sender's retry starts one.
    retried = webhook(call, "nightly", "delivery-1")
    assert retried.status_code == 202, retried.text
    assert finished(app, retried.json()["id"])["status"] == "success"
    held.clear()
    active = call("POST", "/scenarios/nightly/runs", {}, actor="operator").json()
    response = webhook(call, "nightly", "delivery-2")
    assert response.status_code == 409 and response.json()["detail"] == {
        "code": "scenario_busy",
        "run": active["id"],
    }
    assert call("DELETE", "/scenarios/nightly").status_code == 409
    held.set()
    finished(app, active["id"])
    scenario = call("GET", "/scenarios/nightly").json()
    fields = {key: scenario[key] for key in ("name", "description", "parameters", "schedules", "webhook")}
    changes = {
        **fields,
        "parameters": [],
        "schedules": [{"cron": "* * * * *", "timezone": "UTC"}],
        "steps": [{"job": "load"}],
        "enabled": False,
        "revision": scenario["revision"],
    }
    assert call("PATCH", "/scenarios/nightly", changes).status_code == 200
    response = webhook(call, "nightly", "delivery-3", {"undeclared": "kept out"})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "scenario_disabled"
    # Values refused before validation are not recorded.
    assert history(call, "nightly")[0]["parameters"] == {}
    count = len(history(call, "nightly"))
    app.state.scenarios.tick(datetime(2100, 1, 1, tzinfo=UTC))
    assert len(history(call, "nightly")) == count
    # A disabled scenario still runs when someone asks for it.
    assert call("POST", "/scenarios/nightly/runs", {}, actor="operator").status_code == 202


def test_retries_of_a_refused_delivery_share_one_record_and_one_notification(instance, held, receiver):
    app, _, call, _ = instance
    store, scenarios = app.state.services.store, app.state.scenarios
    base, received = receiver
    settings = {"destinations": [{"name": "Ops", "kind": "webhook", "url": base + "/hook"}]}
    [ops] = call("PUT", "/notification-settings", settings, actor="admin").json()["destinations"]
    create(instance, webhook=True, notifications=[{"destination": ops["id"], "on": "failure"}])
    job_run = call("POST", "/jobs/load/runs", {}, actor="operator").json()
    for _ in range(3):
        response = webhook(call, "nightly", "delivery-1")
        assert response.status_code == 409 and response.json()["detail"]["code"] == "job_busy"
    [rejected] = history(call, "nightly")
    assert rejected["status"] == "rejected" and rejected["attempts"] == 3
    assert rejected["last_attempt"] > rejected["started"]
    assert rejected["detail"] == {"code": "job_busy", "run": job_run["id"]}
    for thread in list(scenarios.threads):
        thread.join()
    assert [payload["run"]["status"] for _, payload in received] == ["rejected"]
    assert [item["status"] for item in store.get("scenario_run", rejected["id"])["notifications"]] == ["sent"]
    held.set()
    assert join_run(store, job_run["id"])["status"] == "success"
    accepted = webhook(call, "nightly", "delivery-1")
    assert accepted.status_code == 202 and not accepted.json()["duplicate"]
    assert finished(app, accepted.json()["id"])["status"] == "success"
    again = webhook(call, "nightly", "delivery-1")
    assert again.status_code == 202 and again.json()["duplicate"]
    assert again.json()["id"] == accepted.json()["id"]
    assert [(item["id"], item["status"]) for item in history(call, "nightly")] == [
        (accepted.json()["id"], "success"),
        (rejected["id"], "rejected"),
    ]
    assert len(received) == 1


def test_keys_outlive_the_kept_runs_for_seven_days_then_expire(instance):
    app = instance[0]
    store = app.state.services.store
    create(instance)
    instant = datetime.now(UTC)

    def put(run_id, status, days, source="manual"):
        store.put(
            "scenario_run",
            run_id,
            {
                "scenario": "nightly",
                "status": status,
                "started": (instant - timedelta(days=days)).isoformat(timespec="microseconds"),
                "finished": None,
                "trigger": {"source": source},
                "steps": [],
            },
        )

    put("scn_old_delivery", "success", 8, "webhook")
    put("scn_delivery", "failed", 6, "webhook")
    put("scn_launch", "success", 5, "api")
    put("scn_running", "running", 4)
    put("scn_manual", "success", 3)
    put("scn_new", "success", 0)
    with store.transaction():
        for run_id, source, key in (
            ("scn_delivery", "webhook", "d-recent"),
            ("scn_launch", "api", "k-recent"),
            ("scn_old_delivery", "webhook", "d-old"),
        ):
            store.remember_scenario_launch(
                {"scenario": "nightly", "source": source, "key": key, "request_hash": "h"}, run_id
            )
    # The old delivery was remembered eight days ago.
    expired = (instant - timedelta(days=1)).isoformat(timespec="microseconds")
    with closing(sqlite3.connect(store.paths.database)) as connection, connection:
        connection.execute("UPDATE scenario_idempotency SET expires = ? WHERE key = 'd-old'", (expired,))
    store.prune_scenario_runs("nightly", keep=1)
    assert [run["id"] for run in store.scenario_runs("nightly")] == [
        "scn_new",
        "scn_running",
        "scn_launch",
        "scn_delivery",
    ]
    assert store.scenario_launch("nightly", "webhook", "d-recent")["run"] == "scn_delivery"
    assert store.scenario_launch("nightly", "api", "k-recent")["run"] == "scn_launch"
    # Each trigger has its own keys; an expired key returns nothing.
    assert store.scenario_launch("nightly", "api", "d-recent") is None
    assert store.scenario_launch("nightly", "webhook", "d-old") is None
    with closing(sqlite3.connect(store.paths.database)) as connection, connection:
        connection.execute("UPDATE scenario_idempotency SET expires = ?", (expired,))
    assert store.scenario_launch("nightly", "webhook", "d-recent") is None
    store.prune_scenario_runs("nightly", keep=1)
    assert [run["id"] for run in store.scenario_runs("nightly")] == ["scn_new", "scn_running"]


def test_webhooks_need_operator_tokens_and_ignore_duplicate_deliveries(instance):
    app, _, call, _ = instance
    create(instance, parameters=["amount"], webhook=True)
    create(instance, "closed")
    assert webhook(call, "nightly", "d1", actor="reader").status_code == 403
    response = webhook(call, "nightly", "d1", actor="outsider")
    assert response.status_code == 404 and response.json()["detail"]["code"] == "scenario_not_found"
    response = webhook(call, "nightly", None)
    assert response.status_code == 422 and response.json()["detail"]["code"] == "invalid_request"
    response = webhook(call, "nightly", "d1", {"other": 1})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "invalid_request"
    response = call(
        "POST",
        "/v1/scenarios/nightly/webhook",
        {"parameters": {}, "sql": "DROP TABLE x"},
        headers={"Webhook-Id": "x"},
    )
    assert response.status_code == 422
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: webhook(call, "nightly", "d1", {"amount": 3}), range(4)))
    assert {response.status_code for response in responses} == {202}
    assert len({response.json()["id"] for response in responses}) == 1
    assert sorted(response.json()["duplicate"] for response in responses) == [False, True, True, True]
    run = finished(app, responses[0].json()["id"])
    assert run["status"] == "success" and run["parameters"] == {"amount": 3}
    again = webhook(call, "nightly", "d1", {"amount": 3})
    assert again.status_code == 202 and again.json()["id"] == run["id"] and again.json()["duplicate"]
    assert again.json()["status"] == "success" and again.json()["steps"][0]["run"]
    # The same delivery identifier with another body is refused, as an idempotency key is.
    response = webhook(call, "nightly", "d1", {"amount": 4})
    assert response.status_code == 422 and response.json()["detail"] == {"code": "invalid_request"}
    assert len(history(call, "nightly")) == 1
    response = webhook(call, "closed", "d1")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "webhook_disabled"
    assert history(call, "closed")[0]["status"] == "rejected"
    openapi = call("GET", "/v1/openapi.json").json()
    assert "/api/v1/scenarios/{scenario}/webhook" in openapi["paths"]


def v1(call, method, path, data=None, actor="operator", key=None):
    headers = {"Idempotency-Key": key} if key else None
    return call(method, "/v1" + path, data, actor=actor, headers=headers)


def test_v1_scenarios_launch_read_wait_and_replay(instance):
    app, tree, call, _ = instance
    store = app.state.services.store
    create(instance, steps=("load", "report"), parameters=["amount"], description="Two steps")
    create(instance, "other")
    assert [item["slug"] for item in v1(call, "GET", "/scenarios", actor="reader").json()] == [
        "nightly",
        "other",
    ]
    assert v1(call, "GET", "/scenarios", actor="outsider").json() == []
    scenario = v1(call, "GET", "/scenarios/nightly", actor="reader").json()
    assert scenario == {
        "slug": "nightly",
        "name": "Nightly",
        "description": "Two steps",
        "project": tree["project"],
        "enabled": True,
        "webhook": False,
        "steps": [{"job": "load", "run_if": "success"}, {"job": "report", "run_if": "success"}],
        "parameters": [{"name": "amount", "type": "number"}],
        "schedules": [],
        "last_run": None,
    }
    response = v1(call, "GET", "/scenarios/nightly", actor="outsider")
    assert response.status_code == 404 and response.json()["detail"] == {"code": "scenario_not_found"}
    body = {"parameters": {"amount": 5}, "trigger": {"source": "airflow", "reference": "sales/1"}}
    response = v1(call, "POST", "/scenarios/nightly/runs", body, actor="reader", key="k1")
    assert response.status_code == 403 and response.json()["detail"] == {"code": "forbidden"}
    response = v1(call, "POST", "/scenarios/nightly/runs", body, actor="outsider", key="k1")
    assert response.status_code == 404 and response.json()["detail"] == {"code": "scenario_not_found"}
    for invalid in ({"parameters": {"amount": "five"}}, {"parameters": {"other": 1}}, {"confirmed": True}):
        response = v1(call, "POST", "/scenarios/nightly/runs", invalid, key="k1")
        assert response.status_code == 422 and response.json()["detail"]["code"] == "invalid_request"
    accepted = v1(call, "POST", "/scenarios/nightly/runs", body, key="k1")
    assert accepted.status_code == 202, accepted.text
    run = accepted.json()
    assert run["trigger"] == {"source": "api", "client": "airflow", "reference": "sales/1"}
    assert run["requester"] == {"id": run["requester"]["id"], "username": "operator", "token_name": "Tests"}
    assert run["parameters"] == {"amount": 5} and not run["duplicate"]
    assert run["links"] == {
        "self": f"/api/v1/scenario-runs/{run['id']}",
        "cancel": f"/api/v1/scenario-runs/{run['id']}/cancel",
    }
    done = v1(call, "GET", f"/scenario-runs/{run['id']}?wait=30", actor="reader").json()
    assert done["status"] == "success" and done["finished"] and done["error"] is None
    assert [(step["job"], step["status"]) for step in done["steps"]] == [
        ("load", "success"),
        ("report", "success"),
    ]
    # Each step is a Job run, which a client follows with its log.
    step = v1(call, "GET", f"/runs/{done['steps'][0]['run']}", actor="reader").json()
    assert step["job"] == "load" and step["variables"]["amount"] == {
        "type": "number",
        "value": 5,
        "source": "launch",
        "error": None,
        "from": None,
        "state": None,
        "code": None,
        "resolution": None,
        "producer_run": None,
        "producer_commit": None,
    }
    assert step["trigger"] == {"source": "scenario", "reference": f"nightly/{run['id']}"}
    assert v1(call, "GET", "/scenarios/nightly", actor="reader").json()["last_run"] == done
    # The same key and body return the run; another body with that key is refused.
    reordered = {"trigger": {"reference": "sales/1", "source": "airflow"}, "parameters": {"amount": 5}}
    replay = v1(call, "POST", "/scenarios/nightly/runs", reordered, key="k1")
    assert replay.status_code == 202 and replay.json() == {**done, "duplicate": True}
    response = v1(call, "POST", "/scenarios/nightly/runs", {"parameters": {"amount": 6}}, key="k1")
    assert response.status_code == 422 and response.json()["detail"] == {"code": "invalid_request"}
    # Keys belong to their trigger: a webhook delivery with the same identifier is another key.
    assert len(history(call, "nightly")) == 1
    other = v1(call, "POST", "/scenarios/other/runs", {}, key="k1")
    assert other.status_code == 202 and other.json()["trigger"] == {
        "source": "api",
        "client": None,
        "reference": None,
    }
    finished(app, other.json()["id"])
    for method, suffix in (("GET", ""), ("POST", "/cancel")):
        response = v1(call, method, f"/scenario-runs/{run['id']}{suffix}", actor="outsider")
        assert response.status_code == 404 and response.json()["detail"] == {"code": "scenario_run_not_found"}
        response = v1(call, method, f"/scenario-runs/scn_missing{suffix}")
        assert response.status_code == 404 and response.json()["detail"] == {"code": "scenario_run_not_found"}
    assert store.scenario_run_status(run["id"]) == "success"


def test_v1_scenario_launches_are_refused_without_a_record_and_canceled(instance, held):
    app, _, call, _ = instance
    store = app.state.services.store
    create(instance, enabled=False)
    job_run = call("POST", "/jobs/load/runs", {}, actor="operator").json()
    response = v1(call, "POST", "/scenarios/nightly/runs", {}, key="later")
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "job_busy", "run": job_run["id"]}
    # An API caller reads the refusal, like a person: nothing is recorded or remembered.
    assert history(call, "nightly") == []
    held.set()
    join_run(store, job_run["id"])
    held.clear()
    # A disabled scenario still runs when someone asks for it.
    run = v1(call, "POST", "/scenarios/nightly/runs", {}, key="later").json()
    response = v1(call, "POST", "/scenarios/nightly/runs", {}, key="another")
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "scenario_busy", "run": run["id"]}
    wait_until(lambda: store.get("scenario_run", run["id"])["steps"][0].get("run"))
    started = time.monotonic()
    waited = v1(call, "GET", f"/scenario-runs/{run['id']}?wait=0.3", actor="reader").json()
    assert time.monotonic() - started >= 0.3 and waited["status"] == "running"
    response = v1(call, "POST", f"/scenario-runs/{run['id']}/cancel", actor="reader")
    assert response.status_code == 403 and response.json()["detail"] == {"code": "forbidden"}
    canceling = v1(call, "POST", f"/scenario-runs/{run['id']}/cancel").json()
    assert canceling["status"] == "canceling"
    held.set()
    canceled = v1(call, "GET", f"/scenario-runs/{run['id']}?wait=30").json()
    assert canceled["status"] == "canceled"
    assert canceled["steps"][0]["status"] == "canceled" and canceled["steps"][0]["run"]
    assert v1(call, "POST", f"/scenario-runs/{run['id']}/cancel").json() == canceled


def test_protected_environments_need_a_person_to_confirm(instance):
    app, tree, call, _ = instance
    response = call(
        "POST",
        f"/projects/{tree['project']}/jobs",
        {
            "slug": "load-prod",
            "name": "Load prod",
            "environment": "prod",
            "target": {"kind": "tag", "ref": "v1"},
        },
    )
    assert response.status_code == 201, response.text
    create(instance, steps=("load", "load-prod"), webhook=True)
    response = call("POST", "/scenarios/nightly/runs", {}, actor="operator")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "confirmation_required"
    assert [item["id"] for item in response.json()["detail"]["environments"]] == ["prod"]
    response = call("POST", "/scenarios/nightly/runs", {"confirmed": True}, actor="operator")
    assert response.status_code == 202
    assert finished(app, response.json()["id"])["status"] == "success"
    # Creating the scenario confirmed its environments for automatic triggers and API launches.
    response = webhook(call, "nightly", "confirmed-by-definition")
    assert response.status_code == 202
    assert finished(app, response.json()["id"])["status"] == "success"
    response = v1(call, "POST", "/scenarios/nightly/runs", {})
    assert response.status_code == 202
    assert finished(app, response.json()["id"])["status"] == "success"


def test_cancellation_stops_the_active_step_and_skips_the_rest(instance, held, monkeypatch):
    app, _, call, _ = instance
    # The step's run is canceled right away, not at the scenario's next poll.
    monkeypatch.setattr(scenarios_module, "POLL", 2)
    create(instance, steps=("load", {"job": "report", "run_if": "always"}))
    run = call("POST", "/scenarios/nightly/runs", {}, actor="operator").json()
    store = app.state.services.store
    wait_until(lambda: store.get("scenario_run", run["id"])["steps"][0].get("run"))
    assert call("POST", f"/scenario-runs/{run['id']}/cancel", {}, actor="reader").status_code == 403
    response = call("POST", f"/scenario-runs/{run['id']}/cancel", {}, actor="operator")
    assert response.status_code == 200 and response.json()["status"] == "canceling"
    held.set()
    run = finished(app, run["id"])
    assert run["status"] == "canceled"
    assert [step["status"] for step in run["steps"]] == ["canceled", "skipped"]
    assert (
        call("POST", f"/scenario-runs/{run['id']}/cancel", {}, actor="operator").json()["status"]
        == "canceled"
    )


def test_schedules_survive_restarts_and_record_missed_occurrences(tmp_path):
    home = tmp_path / "instance"
    app = create_app(home, watch=False, schedule=False)
    with TestClient(app) as client:
        instance = setup(app, client)
        create(instance, schedules=[{"cron": "0 2 * * *", "timezone": "Europe/Paris"}])
        store = app.state.services.store
        scenario = store.get("scenario", "nightly")
        scenario["schedules"][0]["next"] = "2026-01-01T01:00:00+00:00"
        store.put("scenario", "nightly", scenario)
    app = create_app(home, watch=False, schedule=False)
    with TestClient(app):
        scenarios, store = app.state.scenarios, app.state.services.store
        assert store.get("scenario", "nightly")["schedules"][0]["next"] == "2026-01-01T01:00:00+00:00"
        # Restarted shortly after the third occurrence: two were missed, the third runs late.
        scenarios.tick(at("2026-01-03T01:01:30+00:00"))
        launched, missed = store.scenario_runs("nightly")
        assert missed["status"] == "missed" and launched["status"] in ("running", "success")
        assert missed["trigger"]["missed"] == 2
        assert missed["trigger"]["occurrence"] == "2026-01-01T01:00:00+00:00"
        assert launched["trigger"] == {
            "source": "schedule",
            "cron": "0 2 * * *",
            "timezone": "Europe/Paris",
            "occurrence": "2026-01-03T01:00:00+00:00",
        }
        assert launched["requester"]["username"] == "schedule"
        assert finished(app, launched["id"])["status"] == "success"
        assert store.get("scenario", "nightly")["schedules"][0]["next"] == "2026-01-04T01:00:00+00:00"
        scenarios.tick(at("2026-01-03T01:02:00+00:00"))
        assert len(store.scenario_runs("nightly")) == 2


def test_a_long_downtime_still_runs_the_current_occurrence(instance, monkeypatch):
    app, _, _, _ = instance
    create(instance, schedules=[{"cron": "* * * * *", "timezone": "UTC"}])
    scenarios, store = app.state.scenarios, app.state.services.store
    scenario = store.get("scenario", "nightly")
    scenario["schedules"][0]["next"] = "2026-01-01T00:00:00+00:00"
    store.put("scenario", "nightly", scenario)
    count = Schedule.count
    free = []

    def counted(*args):
        # Another thread can take the scenarios lock while missed occurrences are counted.
        thread = threading.Thread(
            target=lambda: free.append(scenarios.lock.acquire(timeout=5) and scenarios.lock.release() is None)
        )
        thread.start()
        thread.join()
        return count(*args)

    monkeypatch.setattr(Schedule, "count", counted)
    started = time.perf_counter()
    scenarios.tick(at("2026-01-04T00:00:30+00:00"))
    assert time.perf_counter() - started < 1
    assert free == [True]
    launched, missed = store.scenario_runs("nightly")
    # Three days of minutes, but the last one, which runs.
    assert missed["status"] == "missed" and missed["trigger"]["missed"] == 3 * 24 * 60
    assert missed["trigger"]["occurrence"] == "2026-01-01T00:00:00+00:00"
    assert launched["trigger"]["occurrence"] == "2026-01-04T00:00:00+00:00"
    assert finished(app, launched["id"])["status"] == "success"


def occurrences(schedule, start, end):
    """Every distinct instant of the matching wall-clock times, by brute force."""
    found, day = set(), start.astimezone(ZoneInfo(schedule.timezone)).date() - timedelta(days=1)
    while day <= end.astimezone(ZoneInfo(schedule.timezone)).date() + timedelta(days=1):
        if schedule.matches(day):
            for hour in schedule.hours:
                for minute in schedule.minutes:
                    instant = schedule.instant(datetime(day.year, day.month, day.day, hour, minute))
                    if start <= instant < end:
                        found.add(instant)
        day += timedelta(days=1)
    return sorted(found)


@pytest.mark.parametrize(
    ("cron", "timezone", "start", "end"),
    [
        ("* * * * *", "Europe/Paris", "2026-03-28T22:17:30+00:00", "2026-03-29T03:31:00+00:00"),
        ("* * * * *", "Europe/Paris", "2026-10-24T23:59:00+00:00", "2026-10-25T03:00:00+00:00"),
        ("*/30 1-3 * * *", "Europe/Paris", "2026-03-01T00:00:00+00:00", "2026-04-15T00:00:00+00:00"),
        ("*/30 1-3 * * *", "Europe/Paris", "2026-10-20T01:45:00+00:00", "2026-11-02T00:00:00+00:00"),
        ("30 2 * * *", "Europe/Paris", "2026-03-27T00:00:00+00:00", "2026-10-30T00:00:00+00:00"),
        # Starting when the skipped 02:30 runs, and during the repeated hour.
        ("30 2 * * *", "Europe/Paris", "2026-03-29T01:00:00+00:00", "2026-03-31T00:00:00+00:00"),
        ("*/30 1-3 * * *", "Europe/Paris", "2026-10-25T01:10:00+00:00", "2026-10-26T03:00:00+00:00"),
        (
            "*/7 9-17 * * mon-fri",
            "America/New_York",
            "2026-03-05T14:03:00+00:00",
            "2026-11-10T20:00:00+00:00",
        ),
        ("0 9 13 * fri", "UTC", "2026-01-13T09:00:00+00:00", "2027-01-01T00:00:00+00:00"),
        ("0 0 29 2 *", "UTC", "2026-01-01T00:00:00+00:00", "2029-01-01T00:00:00+00:00"),
    ],
)
def test_occurrence_counts_match_every_wall_clock_time(cron, timezone, start, end):
    schedule = Schedule.parse(cron, timezone)
    start, end = at(start), at(end)
    expected = occurrences(schedule, start, end)
    assert schedule.count(start, end) == len(expected)
    assert schedule.between(start, end, limit=len(expected) + 1) == expected
    if expected:
        assert schedule.next_after(start - timedelta(microseconds=1)) == expected[0]
        assert [schedule.next_after(item) for item in expected[:-1]] == expected[1:]


def test_restart_interrupts_active_scenario_runs(tmp_path):
    home = tmp_path / "instance"
    app = create_app(home, watch=False, schedule=False)
    with TestClient(app) as client:
        instance = setup(app, client)
        create(instance, steps=("load", "report"))
        store = app.state.services.store
        store.put(
            "scenario_run",
            "scn_left",
            {
                "scenario": "nightly",
                "status": "running",
                "started": "2026-01-01T00:00:00+00:00",
                "finished": None,
                "name": "Nightly",
                "project": instance[1]["project"],
                "trigger": {"source": "manual"},
                "requester": None,
                "parameters": {},
                "steps": [
                    {"job": "load", "name": "Load", "run_if": "success", "status": "running"},
                    {"job": "report", "name": "Report", "run_if": "success", "status": "pending"},
                ],
                "notify": [],
                "notifications": [],
            },
        )
    app = create_app(home, watch=False, schedule=False)
    with TestClient(app):
        run = app.state.services.store.get("scenario_run", "scn_left")
        assert run["status"] == "interrupted" and run["finished"]
        assert [step["status"] for step in run["steps"]] == ["interrupted", "skipped"]


@pytest.fixture
def receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            received.append((self.path, json.loads(body)))
            self.send_response(204 if self.path == "/hook" else 500)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", received
    server.shutdown()
    server.server_close()


def test_notifications_follow_outcome_rules_and_failures_are_recorded_apart(instance, receiver):
    app, _, call, _ = instance
    base, received = receiver
    settings = {
        "destinations": [
            {"name": "Ops", "kind": "webhook", "url": base + "/hook"},
            {"name": "Failing", "kind": "webhook", "url": base + "/error"},
        ]
    }
    assert call("PUT", "/notification-settings", settings).status_code == 403
    saved = call("PUT", "/notification-settings", settings, actor="admin")
    assert saved.status_code == 200, saved.text
    ops, failing = saved.json()["destinations"]
    assert "url" not in ops and ops["url_host"] == base.removeprefix("http://")
    # A blank URL keeps the saved one; the URL never comes back.
    kept = call(
        "PUT",
        "/notification-settings",
        {
            "destinations": [
                {"id": ops["id"], "name": "Ops", "kind": "webhook"},
                {**settings["destinations"][1], "id": failing["id"]},
            ]
        },
        actor="admin",
    )
    assert kept.status_code == 200 and kept.json()["destinations"][0]["url_host"] == ops["url_host"]
    with closing(sqlite3.connect(app.state.services.store.paths.database)) as connection:
        stored = json.dumps(
            connection.execute("SELECT value FROM setting WHERE id = 'notifications'").fetchone()
        )
    assert "/hook" not in stored and "/error" not in stored
    assert call("GET", "/notification-destinations", actor="reader").json() == [
        {"id": ops["id"], "name": "Ops", "kind": "webhook"},
        {"id": failing["id"], "name": "Failing", "kind": "webhook"},
    ]
    email = {"destinations": [{"name": "Team", "kind": "email", "recipients": ["team@example.com"]}]}
    response = call("PUT", "/notification-settings", email, actor="admin")
    assert response.status_code == 422 and "SMTP" in response.json()["error"]
    assert (
        call("POST", "/notification-settings/test", {"destination": ops["id"]}, actor="admin").status_code
        == 200
    )
    assert [(path, payload["event"]) for path, payload in received] == [("/hook", "test")]
    response = call("POST", "/notification-settings/test", {"destination": failing["id"]}, actor="admin")
    assert response.status_code == 502 and "HTTP 500" in response.json()["error"]
    received.clear()
    notifications = [
        {"destination": ops["id"], "on": "always"},
        {"destination": failing["id"], "on": "failure"},
    ]
    create(instance, notifications=notifications)
    run = finished(app, call("POST", "/scenarios/nightly/runs", {}, actor="operator").json()["id"])
    wait_until(lambda: app.state.services.store.get("scenario_run", run["id"])["notifications"])
    run = app.state.services.store.get("scenario_run", run["id"])
    assert run["status"] == "success"
    assert [(item["name"], item["status"]) for item in run["notifications"]] == [("Ops", "sent")]
    [(path, payload)] = received
    assert path == "/hook" and payload["event"] == "scenario.finished"
    assert payload["run"]["status"] == "success" and payload["scenario"]["slug"] == "nightly"
    assert payload["steps"][0]["status"] == "success" and "Nightly" in payload["text"]
    received.clear()
    create(instance, "fragile", steps=("broken",), notifications=notifications)
    run = finished(app, call("POST", "/scenarios/fragile/runs", {}, actor="operator").json()["id"])
    wait_until(lambda: app.state.services.store.get("scenario_run", run["id"])["notifications"])
    run = app.state.services.store.get("scenario_run", run["id"])
    # A failed delivery is recorded on its own; it changes nothing else and is not retried.
    assert run["status"] == "failed" and len(run["steps"]) == 1
    assert [(item["name"], item["status"]) for item in run["notifications"]] == [
        ("Ops", "sent"),
        ("Failing", "failed"),
    ]
    assert "HTTP 500" in run["notifications"][1]["error"]
    assert sorted(path for path, _ in received) == ["/error", "/hook"]
    assert len(app.state.services.store.all("run")) == 2


def test_a_clean_shutdown_leaves_runs_to_the_restart_that_notifies_them(instance, held, receiver):
    app, _, call, _ = instance
    base, received = receiver
    settings = {"destinations": [{"name": "Ops", "kind": "webhook", "url": base + "/hook"}]}
    [ops] = call("PUT", "/notification-settings", settings, actor="admin").json()["destinations"]
    create(instance, notifications=[{"destination": ops["id"], "on": "failure"}])
    run = call("POST", "/scenarios/nightly/runs", {}, actor="operator").json()
    scenarios, store = app.state.scenarios, app.state.services.store
    wait_until(lambda: store.get("scenario_run", run["id"])["steps"][0].get("run"))
    scenarios.closing = True
    try:
        wait_until(lambda: "nightly" not in scenarios.active)
        assert store.get("scenario_run", run["id"])["status"] == "running"
        scenarios.recover()
    finally:
        scenarios.closing = False
    wait_until(lambda: store.get("scenario_run", run["id"])["notifications"])
    stored = store.get("scenario_run", run["id"])
    assert stored["status"] == "interrupted" and stored["notifications"][0]["status"] == "sent"
    assert [payload["run"]["status"] for _, payload in received] == ["interrupted"]


def test_deliveries_never_raise_and_hide_url_credentials(instance, monkeypatch):
    assert host("https://bot:s3cret@hooks.example.com:8443/path") == "hooks.example.com:8443"
    assert host("https://hooks.example.com/path") == "hooks.example.com"
    app, _, call, _ = instance
    settings = {
        "destinations": [{"name": "Ops", "kind": "webhook", "url": "https://bot:s3cret@example.com/x"}]
    }
    [ops] = call("PUT", "/notification-settings", settings, actor="admin").json()["destinations"]
    assert ops["url_host"] == "example.com"
    notifications = app.state.scenarios.notifications

    def refuse(destination, message):
        raise ValueError("Header values may not contain linefeed or carriage return characters")

    monkeypatch.setattr(notifications, "deliver", refuse)
    delivery = notifications.send(ops["id"], {"subject": "Bad\nname", "text": "", "payload": {}})
    assert delivery["status"] == "failed" and delivery["error"] == "Delivery failed: ValueError"
