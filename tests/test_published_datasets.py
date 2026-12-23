"""Published datasets: which runs update a copy, what it holds, and who reads it."""

import io
import json
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from fastapi.testclient import TestClient
from helpers import join_run, wait_until
from test_partitions import bundle as partitioned_bundle

from duckpad import published_copies, published_datasets
from duckpad.app import create_app
from duckpad.backup import create_backup, restore_backup
from duckpad.bundle import bundle_to_files
from duckpad.published_datasets import unique_key
from duckpad.schemas import JobLaunch
from duckpad.util import Problem

PASSWORD = "published-test-password"
EMAIL = "ada@example.test"
ORDERS = f"""-- @label Order margin
-- @output result
SELECT 'O' || i AS order_id,
       '{EMAIL}' AS email,
       (i * 10)::DECIMAL(12, 2) AS amount,
       170141183460469231731687303715884105727::HUGEINT AS huge
FROM range(1, 4) t(i);
-- @test order_id_unique
SELECT order_id FROM {{{{ result }}}} GROUP BY order_id HAVING COUNT(*) > 1;
"""
SHOWN, HIDDEN = ["order_id", "amount", "huge"], ["email"]


def flow(project, *nodes, edges=()):
    return json.dumps({"id": project, "name": "Margin", "nodes": list(nodes), "edges": list(edges)})


def files_of(project, sql=ORDERS):
    return {
        "flow.json": flow(project, {"id": "orders", "template": "orders", "params": {}}),
        "templates/orders.sql": sql,
    }


class Instance:
    """An instance with one project, an account per role, and shortcuts for what the tests repeat."""

    def __init__(self, app, client):
        self.app, self.client, self.services = app, client, app.state.services
        self.engine, self.store, self.projects = (
            self.services.engine,
            self.services.store,
            self.services.projects,
        )
        self.datasets = self.engine.published_datasets
        self.accounts, self.headers = {}, {}
        for role in ("owner", "reader", "operator", "editor", "outsider"):
            self.accounts[role] = app.state.auth.create_user(role, PASSWORD)
            self.headers[role] = {"cookie": f"duckpad_session={app.state.auth.login(role, PASSWORD)}"}
        self.tree = self.call("POST", "/projects", {"name": "Customer margin"})
        self.project, self.main = self.tree["project"], self.tree["id"]
        for role in ("reader", "operator", "editor"):
            app.state.access.member(self.project, self.accounts[role]["id"], role)

    def request(self, method, path, data=None, actor="owner"):
        return self.client.request(method, "/api" + path, headers=self.headers[actor], json=data)

    def call(self, method, path, data=None, actor="owner"):
        response = self.request(method, path, data, actor)
        assert response.is_success, response.text
        return response.json()

    def write(self, worktree=None, sql=ORDERS, **files):
        worktree = worktree or self.main
        snapshot = self.projects.snapshot(worktree)
        return self.projects.write(
            worktree, snapshot["revision"], {**snapshot["files"], **files_of(self.project, sql), **files}
        )["commit"]

    def run(self, worktree=None, environment="prod", expected="success", **options):
        launched = self.engine.launch(worktree or self.main, environment, **options)
        run = join_run(self.store, launched["id"])
        assert run["status"] == expected, run.get("error")
        return run

    def job(self, slug, kind="branch", ref="main", environment="prod"):
        target = {"kind": kind, "ref": ref}
        data = {"slug": slug, "name": slug.title(), "environment": environment, "target": target}
        self.call("POST", f"/projects/{self.project}/jobs", data)

    def run_job(self, slug, expected="success"):
        launched = self.call("POST", f"/jobs/{slug}/runs", {})
        run = join_run(self.store, launched["id"])
        assert run["status"] == expected, run.get("error")
        return run

    def publish(self, actor="owner", **changes):
        data = {
            "id": "order_margin",
            "name": "Order margin",
            "node": "orders",
            "shown": SHOWN,
            "hidden": HIDDEN,
            **changes,
        }
        return self.request("POST", f"/projects/{self.project}/published-datasets", data, actor)

    def view(self, actor="owner", dataset="order_margin"):
        return self.call("GET", f"/published-datasets/{dataset}", actor=actor)

    def change(self, actor="owner", dataset="order_margin", **changes):
        revision = self.view(dataset=dataset)["revision"]
        data = {"revision": revision, **changes}
        return self.request("PATCH", f"/published-datasets/{dataset}", data, actor)

    def rows(self, actor="owner", dataset="order_margin", **query):
        path = f"/published-datasets/{dataset}/rows?" + "&".join(f"{k}={v}" for k, v in query.items())
        return self.call("GET", path, actor=actor)

    def copy_files(self):
        return sorted(self.store.paths.published_project(self.project).glob("*.duckdb*"))


@pytest.fixture
def instance(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        instance = Instance(app, client)
        instance.write()
        yield instance


def test_runs_and_jobs_of_main_in_the_catalog_environment_update_the_copy(instance):
    published = instance.publish()
    assert published.status_code == 201, published.text
    waiting = published.json()
    assert waiting["data"] is None and waiting["environment"]["id"] == "prod"
    refused = instance.request("GET", "/published-datasets/order_margin/rows")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "published_dataset_waiting"

    run = instance.run()
    view = instance.view()
    assert view["data"]["run"] == run["id"] and view["data"]["count"] == 3
    assert view["data"]["updated"] == run["finished"] and view["data"]["commit"] == run["commit"]
    assert view["data"]["branch"] == "main" and view["data"]["job"] is None
    assert view["data"]["tests"] == [{"name": "order_id_unique", "status": "ok"}]
    state = run["nodes"]["orders"]["published_datasets"]
    assert state == [{"id": "order_margin", "name": "Order margin", "status": "updated"}]

    instance.job("nightly")
    run = instance.run_job("nightly")
    assert instance.view()["data"]["run"] == run["id"]
    assert instance.view()["data"]["job"] == {"slug": "nightly", "name": "Nightly"}

    commit = instance.projects.snapshot(instance.main)["commit"]
    instance.projects.versioning.create_tag(instance.main, "v1", commit, "Accepted")
    # The tag stays in the history of main after another commit.
    instance.write(sql=ORDERS + "\n")
    instance.job("tagged", "tag", "v1")
    run = instance.run_job("tagged")
    assert instance.view()["data"]["run"] == run["id"] and instance.view()["data"]["tag"] == "v1"
    assert len(instance.copy_files()) == 1


def test_other_branches_and_environments_never_update_a_copy(instance):
    instance.publish()
    first = instance.run()
    branch = instance.projects.branch(instance.main, "draft")
    instance.projects.versioning.create_tag(
        instance.main, "same", instance.projects.snapshot(instance.main)["commit"], "Same commit as draft"
    )
    instance.run(branch["id"])
    # Its commit is in the history of main, but the Job follows another branch.
    instance.job("draft-job", ref="draft")
    instance.run_job("draft-job")
    instance.run(environment="dev")
    instance.job("dev-job", environment="dev")
    instance.run_job("dev-job")
    instance.write(branch["id"], ORDERS.replace("range(1, 4)", "range(1, 9)"))
    instance.projects.versioning.create_tag(
        branch["id"], "unmerged", instance.projects.snapshot(branch["id"])["commit"], "Not on main"
    )
    instance.job("unmerged-job", "tag", "unmerged")
    instance.run_job("unmerged-job")
    assert instance.view()["data"]["run"] == first["id"] and instance.view()["data"]["count"] == 3


def test_a_run_that_does_not_succeed_keeps_the_copy_and_its_date(instance, monkeypatch):
    instance.publish()
    instance.run()
    before = instance.view()["data"]
    broken = {
        "flow.json": flow(
            instance.project,
            {"id": "orders", "template": "orders", "params": {}},
            {"id": "broken", "template": "broken", "params": {}},
        ),
        "templates/broken.sql": "-- @output result\nSELECT 1 / 'x' AS value;",
    }
    instance.write(**broken)
    run = instance.run(expected="partial_failure")
    assert run["nodes"]["orders"]["status"] == "success"
    assert "published_datasets" not in run["nodes"]["orders"]
    assert instance.view()["data"] == before
    # A failing test fails the published output itself.
    instance.write(sql=ORDERS.replace("'O' || i", "'O'"))
    instance.run(target="orders", expected="failed")
    assert instance.view()["data"] == before

    # Canceled while its copy is written, after every node succeeded.
    instance.write(sql=ORDERS.replace("range(1, 4)", "range(1, 6)"))
    write, token = published_datasets.write_copy, {}

    def canceled_write(*arguments):
        write(*arguments)
        token["run"]["cancel"].set()

    monkeypatch.setattr(published_datasets, "write_copy", canceled_write)
    persist = instance.engine.runs.journal.persist

    def remember(run, *arguments, **options):
        token["run"] = instance.engine.active.get(instance.main, token.get("run"))
        return persist(run, *arguments, **options)

    monkeypatch.setattr(instance.engine.runs.journal, "persist", remember)
    run = instance.run(target="orders", expected="canceled")
    assert "published_datasets" not in run["nodes"]["orders"]
    assert instance.view()["data"] == before and len(instance.copy_files()) == 1


def test_a_run_started_before_the_copy_never_replaces_it(instance, monkeypatch):
    instance.publish()
    instance.job("slow")
    entered, release = threading.Event(), threading.Event()
    stage = instance.engine.runs.publisher.stage

    def held(execution, announce):
        if execution.run.get("job"):
            entered.set()
            assert release.wait(30)
        return stage(execution, announce)

    monkeypatch.setattr(instance.engine.runs.publisher, "stage", held)
    slow = instance.call("POST", "/jobs/slow/runs", {})
    assert entered.wait(30)
    recent = instance.run()
    release.set()
    assert join_run(instance.store, slow["id"])["status"] == "success"
    assert instance.view()["data"]["run"] == recent["id"]


def test_the_copy_survives_a_restart_and_a_restored_backup(instance, tmp_path):
    instance.publish(access="everyone")
    instance.run()
    expected = instance.rows()["rows"]
    home = instance.store.paths.home
    (copy,) = instance.copy_files()
    leftover = copy.with_name("copy_0123456789abcdef.duckdb")
    leftover.write_bytes(b"left by a stopped server")
    (home / "published" / "project_deleted").mkdir()
    instance.services.close()

    archive = create_backup(home, tmp_path / "copy.tar.gz")
    for restored in (False, True):
        if restored:
            # A backup is restored where its instance was.
            home.rename(tmp_path / "lost")
            restore_backup(archive)
        app = create_app(home, watch=False, schedule=False)
        with TestClient(app) as client:
            cookie = app.state.auth.login("outsider", PASSWORD)
            headers = {"cookie": f"duckpad_session={cookie}"}
            page = client.get("/api/published-datasets/order_margin/rows", headers=headers)
            assert page.status_code == 200 and page.json()["rows"] == expected
            published = home / "published"
            assert [p.name for p in published.iterdir()] == [instance.project]
            assert [p.name for p in published.glob("*/*.duckdb*")] == [copy.name]


def test_an_excluded_column_is_nowhere_in_the_copy_the_api_or_the_exports(instance):
    instance.publish(access="everyone")
    instance.run()
    (file,) = instance.copy_files()
    assert EMAIL.encode() not in file.read_bytes()
    with duckdb.connect(str(file), read_only=True) as db:
        assert [row[0] for row in db.execute("DESCRIBE data").fetchall()] == SHOWN
    for actor in ("owner", "outsider"):
        page = instance.rows(actor)
        assert [c["name"] for c in page["columns"]] == SHOWN and EMAIL not in json.dumps(page)
        for format in ("csv", "parquet"):
            path = f"/published-datasets/order_margin/export?format={format}"
            content = instance.request("GET", path, actor=actor)
            assert content.status_code == 200 and EMAIL.encode() not in content.content
            assert f"order_margin.{format}" in content.headers["content-disposition"]
    # Readers outside the project do not learn that a column is excluded.
    assert "email" not in json.dumps(instance.view("outsider"))
    assert instance.view()["hidden_columns"] == ["email"]
    assert not list(file.parent.glob(".temporary/*"))

    # Excluding another column rewrites the copy at once, without a run.
    changed = instance.change(shown=["order_id", "huge"], hidden=["email", "amount"])
    assert changed.status_code == 200, changed.text
    (rewritten,) = instance.copy_files()
    assert rewritten != file and [c["name"] for c in changed.json()["columns"]] == ["order_id", "huge"]
    with duckdb.connect(str(rewritten), read_only=True) as db:
        assert [row[0] for row in db.execute("DESCRIBE data").fetchall()] == ["order_id", "huge"]
    assert changed.json()["data"]["run"] == instance.view()["data"]["run"]


def test_a_column_shown_again_comes_from_the_live_result_or_the_next_run(instance):
    instance.publish()
    run = instance.run()
    view = instance.change(shown=[*SHOWN, "email"], hidden=[]).json()
    assert [c["name"] for c in view["columns"]] == ["order_id", "email", "amount", "huge"]
    assert view["data"]["run"] == run["id"] and view["expected_columns"] == []
    instance.change(shown=SHOWN, hidden=HIDDEN)
    instance.engine.pool.discard(instance.main)
    view = instance.change(shown=[*SHOWN, "email"], hidden=[]).json()
    assert [c["name"] for c in view["columns"]] == SHOWN and view["expected_columns"] == ["email"]
    instance.run()
    assert instance.view()["expected_columns"] == [] and len(instance.view()["columns"]) == 4


def test_a_merge_that_adds_a_column_does_not_expose_it(instance):
    instance.publish(access="everyone")
    instance.run()
    branch = instance.projects.branch(instance.main, "phones")
    instance.write(branch["id"], ORDERS.replace("AS email,", "AS email, '+33 1 23' AS phone,"))
    instance.projects.git(instance.tree["path"], "merge", "--no-edit", "phones")
    instance.projects.on_change(instance.main)
    assert "phone" in instance.projects.snapshot(instance.main)["files"]["templates/orders.sql"]
    instance.run()
    view = instance.view()
    assert [c["name"] for c in view["columns"]] == SHOWN and view["new_columns"] == ["phone"]
    assert b"+33 1 23" not in instance.copy_files()[0].read_bytes()
    assert "phone" not in json.dumps(instance.view("outsider"))
    proposal = instance.call("GET", f"/worktrees/{instance.main}/publication?node=orders")
    assert "phone" in [c["name"] for c in proposal["columns"]]


def test_a_dataset_open_to_everyone_shows_nothing_else_of_its_project(instance):
    instance.write(
        **{
            "flow.json": flow(
                instance.project,
                {"id": "secret_ledger", "template": "ledger", "params": {}},
                {"id": "orders", "template": "orders", "params": {}},
                edges=[
                    {
                        "id": "e",
                        "source": "secret_ledger",
                        "source_handle": "result",
                        "target": "orders",
                        "target_handle": "ledger",
                    }
                ],
            ),
            "templates/ledger.sql": "-- @output result\nSELECT 1 AS id;",
            "templates/orders.sql": ORDERS.replace(
                "-- @output result", "-- @input ledger\n-- @output result"
            ).replace("t(i);", "t(i) CROSS JOIN {{ ledger }};")
            + "-- @test email_present\nSELECT order_id FROM {{ result }} WHERE email IS NULL;\n",
        }
    )
    instance.publish(access="everyone")
    instance.run()
    listed = instance.call("GET", "/published-datasets", actor="outsider")
    assert listed == [
        {"id": "order_margin", "name": "Order margin", "project": None, "waiting": False, "failed": False}
    ]
    view = instance.view("outsider")
    assert view["project"] is None and view["role"] is None and view["data"]["count"] == 3
    # The name of a test can tell an excluded column.
    assert [test["name"] for test in view["data"]["tests"]] == ["order_id_unique"]
    assert [t["name"] for t in instance.view()["data"]["tests"]] == ["order_id_unique", "email_present"]
    exposed = json.dumps([view, instance.rows("outsider")])
    for private in (
        "Customer margin",
        instance.project,
        instance.main,
        "secret_ledger",
        "orders",
        "SELECT",
        "email",
    ):
        assert private not in exposed
    for path in (
        f"/worktrees/{instance.main}",
        f"/worktrees/{instance.main}/publication?node=orders",
        f"/projects/{instance.project}/published-datasets",
        f"/runs/{view['data']['run']}",
    ):
        assert instance.request("GET", path, actor="outsider").status_code == 404, path
    assert instance.change("outsider", name="Mine").status_code == 403
    assert instance.request("DELETE", "/published-datasets/order_margin", actor="outsider").status_code == 403

    # Closed again, the dataset does not exist for the same account.
    assert instance.change(access="members").status_code == 200
    assert instance.call("GET", "/published-datasets", actor="outsider") == []
    for path in ("", "/rows", "/export"):
        response = instance.request("GET", "/published-datasets/order_margin" + path, actor="outsider")
        assert response.status_code == 404
        unknown = instance.request("GET", "/published-datasets/unknown" + path, actor="outsider")
        assert unknown.json() == response.json()
    assert instance.view("reader")["project"]["name"] == "Customer margin"


def test_editors_publish_and_only_administrators_open_a_dataset(instance):
    for actor in ("reader", "operator"):
        assert instance.publish(actor).status_code == 403
    assert instance.publish("outsider").status_code == 404
    refused = instance.publish("editor", access="everyone")
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "published_access_admin_only"
    assert instance.publish("editor").status_code == 201
    taken = instance.publish("editor")
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "published_identifier_taken"
    again = instance.publish("editor", id="other")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "published_output_exists"
    assert instance.change("editor", access="everyone").status_code == 403
    assert (
        instance.change("editor", shown=["order_id"], hidden=["email", "amount", "huge"]).status_code == 200
    )
    assert instance.change("reader", name="Mine").status_code == 403
    assert instance.change("owner", access="everyone").status_code == 200
    # Closing a dataset exposes nothing: an Editor can.
    assert instance.change("editor", access="members").status_code == 200
    stale = {"revision": "older", "name": "Other"}
    assert instance.request("PATCH", "/published-datasets/order_margin", stale).status_code == 409
    for invalid in ({"shown": [], "hidden": []}, {"shown": ["order_id"]}, {"shown": ["x"], "hidden": []}):
        assert instance.change(**invalid).status_code == 422
    assert instance.request("DELETE", "/published-datasets/order_margin", actor="reader").status_code == 403
    assert instance.request("DELETE", "/published-datasets/order_margin", actor="editor").status_code == 200
    assert instance.request("GET", "/published-datasets/order_margin").status_code == 404


def test_descriptions_wait_for_the_data_they_describe(instance):
    def describe(text, column, sql=ORDERS):
        documentation = {
            "datasets": {"orders:result": text},
            "columns": {"orders:result": {"amount": column}},
        }
        instance.write(sql=sql, **{"documentation.json": json.dumps(documentation)})

    def shown():
        view = instance.view()
        amount = next(c for c in view["columns"] if c["name"] == "amount")
        return view["description"], amount["description"]

    describe("One row per order.", "In EUR.")
    instance.publish()
    instance.run()
    assert shown() == ("One row per order.", "In EUR.")
    # The computation did not change: a correction shows at once.
    describe("One row per paid order.", "In EUR, VAT excluded.")
    assert shown() == ("One row per paid order.", "In EUR, VAT excluded.")
    # Amounts change with their meaning: readers keep the meaning of the copy they read.
    describe("One row per order.", "In cents.", ORDERS.replace("i * 10", "i * 1000"))
    assert shown() == ("One row per order.", "In EUR.")
    instance.run()
    assert shown() == ("One row per order.", "In cents.")


def test_the_dialog_saves_its_description_on_main_and_a_search_finds_it(instance, monkeypatch):
    # An entry that Duckpad cannot read stays as it was written.
    kept = {"other:result": {"text": "Kept."}}
    instance.write(**{"documentation.json": json.dumps({"datasets": kept})})
    instance.run()
    view = instance.publish(description="Margin of every shipped parcel.").json()
    assert view["description"] == "Margin of every shipped parcel."
    files = instance.projects.snapshot(instance.main)["files"]
    assert json.loads(files["documentation.json"])["datasets"] == {
        **kept,
        "orders:result": "Margin of every shipped parcel.",
    }
    # A valid result that counts is copied when the output is published.
    assert view["data"]["count"] == 3
    for query, found in (("PARCEL margin", 1), ("amount", 1), ("email", 0), ("order_margin", 1)):
        assert len(instance.call("GET", f"/published-datasets?q={query}")) == found, query
    # The words of a search read the meaning of a dataset once.
    read, searched = [], instance.datasets._searched
    monkeypatch.setattr(instance.datasets, "_searched", lambda record: read.append(1) or searched(record))
    assert instance.call("GET", "/published-datasets?q=order margin amount") and len(read) == 1


def test_publishing_copies_only_a_result_that_counts(instance):
    instance.run(environment="dev")
    assert instance.publish().json()["data"] is None
    instance.request("DELETE", "/published-datasets/order_margin")
    instance.job("nightly")
    run = instance.run_job("nightly")
    view = instance.publish().json()
    assert view["data"]["run"] == run["id"] and view["data"]["job"]["slug"] == "nightly"
    instance.request("DELETE", "/published-datasets/order_margin")
    # The result of the Job stays valid, but nothing tells its run counted once it is stale.
    instance.engine.pool.discard(instance.store.get("job", "nightly")["worktree"])
    assert instance.publish().json()["data"] is None


def test_a_kept_result_refreshes_the_date_without_writing_the_copy_again(instance):
    instance.publish()
    instance.run()
    (file,) = instance.copy_files()
    run = instance.run(reuse=True)
    assert run["kept_results"] == 1
    assert run["nodes"]["orders"]["published_datasets"][0]["status"] == "unchanged"
    data = instance.view()["data"]
    assert data["run"] == run["id"] and data["updated"] == run["finished"]
    assert data["tests"] == [{"name": "order_id_unique", "status": "ok"}]
    assert instance.copy_files() == [file]


def test_a_run_that_keeps_its_result_restores_a_missing_copy(instance):
    instance.publish()
    instance.run()
    (file,) = instance.copy_files()
    file.unlink()
    refused = instance.request("GET", "/published-datasets/order_margin/rows")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "published_copy_missing"
    run = instance.run(reuse=True)
    assert run["kept_results"] == 1
    assert run["nodes"]["orders"]["published_datasets"][0]["status"] == "updated"
    assert instance.rows()["count"] == 3


def test_a_failed_write_keeps_the_copy_and_never_fails_the_run(instance, monkeypatch):
    instance.publish(access="everyone")
    first = instance.run()

    def full(*arguments):
        raise OSError(28, "No space left on device", "/private/instance/path")

    with monkeypatch.context() as patch:
        patch.setattr(published_copies.shutil, "copyfileobj", full)
        run = instance.run()
    entry = run["nodes"]["orders"]["published_datasets"][0]
    assert entry["status"] == "failed" and entry["error_detail"]["code"] == "published_copy_failed"
    assert "No space left" in entry["error"] and "/private" not in entry["error"]
    view = instance.view()
    assert view["data"]["run"] == first["id"] and view["failure"]["run"] == run["id"]
    assert instance.rows()["count"] == 3 and len(instance.copy_files()) == 1
    # A reader outside the project knows that the data is late, not why.
    assert instance.view("outsider")["failure"] == {"at": run["finished"]}
    assert instance.call("GET", "/published-datasets")[0]["failed"]
    assert instance.run()["nodes"]["orders"]["published_datasets"][0]["status"] == "updated"
    assert instance.view()["failure"] is None


def test_a_first_copy_that_cannot_be_written_waits_for_the_next_run(instance, monkeypatch):
    instance.publish()
    writes = []

    def full(*arguments):
        writes.append(arguments)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(published_copies.shutil, "copyfileobj", full)
        run = instance.run()
        # The thread of the run also looks for datasets published while it was ending.
        for thread in list(instance.engine.runs.threads):
            thread.join(30)
    assert len(writes) == 1 and instance.view()["failure"]["run"] == run["id"]
    instance.run()
    assert instance.view()["failure"] is None and instance.rows()["count"] == 3


def test_closing_a_dataset_never_waits_for_a_run_that_writes_it(instance, monkeypatch):
    monkeypatch.setattr(published_datasets, "UPDATE_WAIT", 0.5)
    instance.publish(access="everyone")
    instance.run()
    entered, release = threading.Event(), threading.Event()
    write = published_datasets.write_copy

    def held(*arguments):
        entered.set()
        assert release.wait(30)
        write(*arguments)

    monkeypatch.setattr(published_datasets, "write_copy", held)
    launched = instance.engine.launch(instance.main, "prod")
    try:
        assert entered.wait(30)
        closed = instance.change(access="members")
        assert closed.status_code == 200, closed.text
        rows = instance.request("GET", "/published-datasets/order_margin/rows", actor="outsider")
        assert rows.status_code == 404
        # Columns depend on the copy that the run is writing.
        busy = instance.change(shown=["order_id"], hidden=["email", "amount", "huge"])
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "published_dataset_busy"
    finally:
        release.set()
    run = join_run(instance.store, launched["id"])
    view = instance.view()
    assert view["data"]["run"] == run["id"] and view["access"] == "members"


def test_a_run_never_fills_an_identifier_published_again_for_another_output(instance, monkeypatch):
    nodes = [{"id": name, "template": "orders", "params": {}} for name in ("orders", "other")]
    instance.write(**{"flow.json": flow(instance.project, *nodes)})
    instance.publish()
    stage, updating = instance.datasets.stage, instance.datasets.updating

    def published_again(datasets, canceled=None):
        if canceled is not None:
            monkeypatch.setattr(instance.datasets, "updating", updating)
            instance.request("DELETE", "/published-datasets/order_margin")
            assert instance.publish(node="other").status_code == 201
        return updating(datasets, canceled)

    monkeypatch.setattr(instance.datasets, "updating", published_again)
    updates = []

    def staged(execution, announce):
        staging = stage(execution, announce)
        updates.extend(staging.updates)
        return staging

    monkeypatch.setattr(instance.engine.runs.publisher, "stage", staged)
    run = instance.run()
    assert updates == [] and "published_datasets" not in run["nodes"]["orders"]


@pytest.mark.parametrize(
    ("sql", "key"),
    [
        ("SELECT k, count(*) FROM t GROUP BY k HAVING count(*) > 1 ORDER BY k", ["k"]),
        ("SELECT a, b FROM t GROUP BY a, b HAVING count(*) > 1", ["a", "b"]),
        ("SELECT k FROM t WHERE active GROUP BY k HAVING count(*) > 1", None),
        ("SELECT k FROM (SELECT * FROM t WHERE active) GROUP BY k HAVING count(*) > 1", None),
        ("WITH t AS (SELECT * FROM u LIMIT 5) SELECT k FROM t GROUP BY k HAVING count(*) > 1", None),
        ("SELECT k FROM t TABLESAMPLE 1% GROUP BY k HAVING count(*) > 1", None),
        ("SELECT k FROM t GROUP BY k HAVING count(*) > 1 LIMIT 0", None),
        ("SELECT k FROM t GROUP BY k HAVING count(*) > 2", None),
    ],
)
def test_only_a_test_of_every_row_proves_a_key(sql, key):
    assert unique_key({"sql": sql}) == key


def test_readers_finish_on_the_copy_a_run_replaces(instance):
    instance.publish()
    instance.run()
    (old,) = instance.copy_files()
    data = instance.store.get("published_dataset", "order_margin")["data"]
    with instance.datasets.copies.reading(instance.project, data["id"]) as (cursor, relation):
        instance.write(sql=ORDERS.replace("range(1, 4)", "range(1, 9)"))
        instance.run()
        assert instance.rows()["count"] == 8
        assert cursor.execute(f"SELECT count(*) FROM {relation}").fetchone() == (3,)
        assert old.exists()
    assert not old.exists() and len(instance.copy_files()) == 1


def test_types_and_row_order_are_those_of_the_output(instance):
    columns = {
        "huge": "170141183460469231731687303715884105727::HUGEINT",
        "unsigned": "340282366920938463463374607431768211455::UHUGEINT",
        "price": "1234567890123456789012345678901234.56::DECIMAL(38, 2)",
        "kind": "'b'::ENUM('a', 'b')",
        "nested": "{'a': [1, 2]::TINYINT[], 'b': MAP {'k': 1::USMALLINT}}",
        "fixed": "[1, 2, 3]::INTEGER[3]",
        "either": "union_value(n := 1::SMALLINT)",
        "moment": "TIMESTAMPTZ '2026-12-23 10:00:00+00'",
        "nano": "TIMESTAMP_NS '2026-12-23 10:00:00.123456789'",
        "span": "INTERVAL 3 DAY",
        "raw": "'\\xAA'::BLOB",
        "bits": "'101'::BIT",
        "key": "'b7a1b1f4-6a0c-4a3b-9df0-0d6f3f0a7a11'::UUID",
        "rowid": "i",
        'odd "name"': "i",
    }
    projection = ", ".join(
        f'{value} AS "{name.replace(chr(34), chr(34) * 2)}"' for name, value in columns.items()
    )
    instance.write(sql=f"-- @output result\nSELECT {projection} FROM range(200000, 0, -1) t(i);")
    instance.run()
    assert instance.publish(shown=list(columns), hidden=[]).status_code == 201
    output = instance.engine.context(instance.main, "prod").outputs["orders"]["result"]
    view = instance.view()
    assert [(c["name"], c["type"]) for c in view["columns"]] == [
        (c["name"], c["type"]) for c in output.columns
    ]
    (file,) = instance.copy_files()
    with duckdb.connect(str(file), read_only=True) as db:
        assert [row[1] for row in db.execute("DESCRIBE data").fetchall()] == [
            c["type"] for c in output.columns
        ]
    live = instance.engine.preview(instance.main, "prod", "orders", limit=3, offset=150_000)
    page = instance.rows(offset=150_000, limit=3)
    assert [row["values"] for row in page["rows"]] == [row["values"] for row in live["rows"]]
    assert page["rows"][0]["values"][-1] == 50_000 and page["count"] == 200_000
    assert instance.rows(offset=199_999, limit=100)["rows"][-1]["values"][-1] == 1
    exported = instance.request("GET", "/published-datasets/order_margin/export?format=parquet").content
    path = instance.store.paths.home.parent / "export.parquet"
    path.write_bytes(exported)
    described = duckdb.sql(f"DESCRIBE SELECT * FROM '{path}'").fetchall()
    assert [row[0] for row in described] == list(columns)
    text = instance.request("GET", "/published-datasets/order_margin/export").text
    assert io.StringIO(text).readline().startswith("huge,unsigned,price")


def test_a_reading_session_opens_no_other_directory(instance):
    instance.publish()
    instance.run()
    data = instance.store.get("published_dataset", "order_margin")["data"]
    other = instance.store.paths.published / "project_other"
    other.mkdir()
    shutil.copy(instance.copy_files()[0], other / "copy.duckdb")
    with instance.datasets.copies.reading(instance.project, data["id"]) as (cursor, _):
        for path in (other / "copy.duckdb", instance.store.paths.database):
            with pytest.raises((duckdb.Error, Problem)):
                cursor.execute(f"ATTACH '{path}' AS stolen (READ_ONLY)")


def test_an_idle_reading_session_stops_and_starts_again(instance, monkeypatch):
    monkeypatch.setattr(published_copies, "IDLE_SECONDS", 0.05)
    instance.publish()
    instance.run()
    instance.rows()
    session = instance.datasets.copies.session(instance.project)
    wait_until(lambda: session.context is None, 10, "The idle session did not stop")
    assert instance.rows()["count"] == 3


def test_an_output_missing_from_main_keeps_its_last_copy(instance):
    instance.publish()
    run = instance.run()
    renamed = {"flow.json": flow(instance.project, {"id": "margins", "template": "orders", "params": {}})}
    instance.write(**renamed)
    instance.run()
    view = instance.view()
    assert view["output_missing"] and view["data"]["run"] == run["id"] and instance.rows()["count"] == 3
    proposal = instance.call("GET", f"/worktrees/{instance.main}/publication?node=orders")
    assert proposal["refused"] == {"code": "published_output_unmerged"}
    assert proposal["dataset"]["id"] == "order_margin"


def test_the_dialog_explains_what_can_be_published(instance):
    path = f"/worktrees/{instance.main}/publication?node=orders"
    # Saved code already tells the columns, without a run.
    proposal = instance.call("GET", path, actor="editor")
    assert [c["name"] for c in proposal["columns"]] == ["order_id", "email", "amount", "huge"]
    assert proposal["last_run"] is None and proposal["dataset"] is None
    assert proposal["can_publish"] and not proposal["can_open"]
    run = instance.run()
    proposal = instance.call("GET", path, actor="reader")
    assert proposal["last_run"] == {
        "id": run["id"],
        "status": "success",
        "finished": run["finished"],
        "count": 3,
    }
    assert proposal["key"] == {"columns": ["order_id"], "test": "order_id_unique", "passed": True}
    assert not proposal["can_publish"]
    # A node that only exists on a branch has to be merged first.
    branch = instance.projects.branch(instance.main, "draft")
    added = {
        "flow.json": flow(
            instance.project,
            {"id": "orders", "template": "orders", "params": {}},
            {"id": "extra", "template": "orders", "params": {}},
        )
    }
    instance.write(branch["id"], **added)
    proposal = instance.call("GET", f"/worktrees/{branch['id']}/publication?node=extra")
    assert proposal["refused"] == {"code": "published_output_unmerged"}
    assert instance.publish(node="extra").status_code == 409
    assert instance.call("GET", f"/worktrees/{branch['id']}/publication?node=orders")["refused"] is None


def test_an_output_split_into_partitions_points_to_its_collector(instance):
    snapshot = instance.projects.snapshot(instance.main)
    files = bundle_to_files(partitioned_bundle())
    instance.projects.write(instance.main, snapshot["revision"], files)
    proposal = instance.call("GET", f"/worktrees/{instance.main}/publication?node=transform")
    assert proposal["refused"]["code"] == "published_output_partitioned"
    assert [c["node"] for c in proposal["refused"]["collectors"]] == ["collect"]
    refused = instance.publish(node="transform")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "published_output_partitioned"


def test_a_collector_publishes_what_every_partition_computed(instance):
    bundle = partitioned_bundle()
    snapshot = instance.projects.snapshot(instance.main)
    instance.projects.write(instance.main, snapshot["revision"], bundle_to_files(bundle))
    # The columns of a collection are only known once its keys were computed.
    unknown = instance.publish(node="collect", shown=["amount"], hidden=["task"])
    assert unknown.json()["detail"]["code"] == "published_columns_unknown"
    run = instance.run()
    assert instance.publish(node="collect", shown=["amount"], hidden=["task"]).status_code == 201
    assert instance.view()["data"]["run"] == run["id"]
    assert sorted(row["values"][0] for row in instance.rows()["rows"]) == [10, 10, 20]
    # The keys behind the copy are known: main still computes the same data.
    bundle["documentation"] = {"datasets": {"collect:result": "Every batch."}}
    snapshot = instance.projects.snapshot(instance.main)
    instance.projects.write(instance.main, snapshot["revision"], bundle_to_files(bundle))
    assert instance.view()["description"] == "Every batch."
    run = instance.run(reuse=True)
    assert instance.view()["data"]["run"] == run["id"]


def test_a_component_output_is_published_through_its_instance(instance):
    component = {
        "id": "margins",
        "name": "Margins",
        "nodes": [{"id": "inner", "template": "orders", "params": {}}],
        "edges": [],
        "inputs": {},
        "outputs": {"margin": {"node": "inner", "port": "result"}},
        "params": {},
    }
    document = {
        "flow.json": flow(instance.project, {"id": "group", "component": "margins", "params": {}}),
        "components/margins.json": json.dumps(component),
        "documentation.json": json.dumps({"datasets": {"group:margin": "Margins of the group."}}),
    }
    instance.write(**document)
    published = instance.publish(node="group", port="margin")
    assert published.status_code == 201, published.text
    run = instance.run()
    view = instance.view()
    assert view["data"]["run"] == run["id"] and view["description"] == "Margins of the group."
    assert view["data"]["tests"] == [{"name": "order_id_unique", "status": "ok"}]
    assert run["nodes"]["group::inner"]["published_datasets"][0]["status"] == "updated"


def test_a_copy_tells_the_launch_values_of_its_run(instance):
    sql = "-- @output result\n-- @param size: number = {{ var.size }}\nSELECT {{ size }} AS order_id;"
    instance.write(
        sql=sql.replace(" = {{ var.size }}", ""),
        **{
            "variables.json": json.dumps({"size": {"type": "number", "default": 1}}),
            "flow.json": flow(
                instance.project, {"id": "orders", "template": "orders", "params": {"size": {"$var": "size"}}}
            ),
        },
    )
    instance.job("sized")
    published = instance.publish(shown=["order_id"], hidden=[], access="everyone")
    assert published.status_code == 201, published.text
    jobs = instance.app.state.jobs
    launched = jobs.launch("sized", JobLaunch(), instance.accounts["owner"], launch_values={"size": 7})
    assert join_run(instance.store, launched["id"])["status"] == "success"
    view = instance.view("outsider")
    assert view["data"]["launch_values"] == {"size": 7} and instance.rows()["rows"][0]["values"] == [7]
    # Main computes the same data with those values, so its corrected description applies.
    snapshot = instance.projects.snapshot(instance.main)
    documentation = {"datasets": {"orders:result": "The size of the launch."}}
    files = {**snapshot["files"], "documentation.json": json.dumps(documentation)}
    instance.projects.write(instance.main, snapshot["revision"], files)
    assert instance.view()["description"] == "The size of the launch."


def test_deleting_a_project_deletes_its_copies(instance):
    instance.publish()
    instance.run()
    instance.rows()
    directory = instance.store.paths.published_project(instance.project)
    assert directory.is_dir()
    assert instance.request("DELETE", f"/projects/{instance.project}").status_code == 200
    assert not directory.exists() and instance.store.published_datasets() == []


def test_a_run_waits_for_a_column_choice_in_progress(instance, monkeypatch):
    """A run that already wrote its copy must never bring back a column excluded meanwhile."""
    instance.publish()
    instance.run()
    entered, release = threading.Event(), threading.Event()
    project = instance.datasets.copies.project

    def held(*arguments):
        entered.set()
        assert release.wait(30)
        return project(*arguments)

    monkeypatch.setattr(instance.datasets.copies, "project", held)
    answer = SimpleNamespace(response=None)

    def exclude():
        answer.response = instance.change(shown=["order_id"], hidden=["email", "amount", "huge"])

    thread = threading.Thread(target=exclude)
    thread.start()
    assert entered.wait(30)
    launched = instance.engine.launch(instance.main, "prod")
    wait_until(
        lambda: instance.store.get("run", launched["id"]).get("phase") == "publishing", 30, "No publication"
    )
    time.sleep(0.3)
    release.set()
    thread.join(30)
    assert answer.response.status_code == 200, answer.response.text
    run = join_run(instance.store, launched["id"])
    view = instance.view()
    assert view["data"]["run"] == run["id"] and [c["name"] for c in view["columns"]] == ["order_id"]


def test_an_output_published_while_its_run_ends_gets_its_data(instance, monkeypatch):
    stage = instance.engine.runs.publisher.stage

    def publish_after(execution, announce):
        staging = stage(execution, announce)
        assert instance.publish().json()["data"] is None
        return staging

    monkeypatch.setattr(instance.engine.runs.publisher, "stage", publish_after)
    run = instance.run()
    assert instance.view()["data"]["run"] == run["id"]


def test_the_directory_of_copies_is_private(instance):
    instance.publish()
    instance.run()
    (file,) = instance.copy_files()
    assert file.stat().st_mode & 0o777 == 0o600
    for directory in (file.parent, file.parent.parent):
        assert directory.stat().st_mode & 0o777 == 0o700
    assert Path(instance.store.paths.published) == file.parent.parent


def test_a_confirmation_names_the_datasets_a_run_would_replace(instance):
    main, named = instance.main, [{"id": "order_margin", "name": "Order margin"}]
    assert instance.publish().is_success

    def replaced(path, actor="reader"):
        return instance.call("GET", path, actor=actor)

    scope = f"/worktrees/{main}/published-datasets?environment="
    assert replaced(scope + "prod") == named
    assert replaced(scope + "prod&node=orders") == named
    assert replaced(scope + "dev") == []
    feature = instance.projects.branch(main, "feature")["id"]
    assert replaced(f"/worktrees/{feature}/published-datasets?environment=prod") == []

    instance.job("nightly")
    instance.job("branch", ref="feature")
    instance.job("development", environment="dev")
    assert replaced("/jobs/nightly/published-datasets") == named
    assert replaced("/jobs/branch/published-datasets") == []
    assert replaced("/jobs/development/published-datasets") == []
    assert instance.request("GET", "/jobs/nightly/published-datasets", actor="outsider").status_code == 404
