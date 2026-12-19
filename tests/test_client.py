"""`duckpad run` against a real HTTP server: exit codes, signals, timeouts and safe retries."""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
import test_automation
import test_jobs
import uvicorn
from helpers import join_run

from duckpad import client
from duckpad.bundle import bundle_to_files
from duckpad.client_options import server_address
from duckpad.schemas import NewScenario

instance = test_jobs.instance


@pytest.fixture
def server(instance):
    app, _, _, _, users = instance
    test_jobs.create(instance)
    listener = socket.create_server(("127.0.0.1", 0))
    # The test instance already runs its lifespan; this server only adds a real socket.
    http = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=http.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not http.started:
        assert time.monotonic() < deadline, "Test server did not start"
        time.sleep(0.01)
    tokens = {role: headers["authorization"].removeprefix("Bearer ") for role, (_, headers) in users.items()}
    yield app, f"http://127.0.0.1:{listener.getsockname()[1]}", tokens
    http.should_exit = True
    thread.join(10)


def environment(url, token):
    env = {key: value for key, value in os.environ.items() if not key.startswith("DUCKPAD_")}
    env.update(DUCKPAD_SERVER=url, NO_PROXY="*")
    if token is not None:
        env["DUCKPAD_TOKEN"] = token
    return env


def duckpad_run(url, *args, token=None, timeout=60):
    return subprocess.run(
        [sys.executable, "-m", "duckpad", "run", *args],
        env=environment(url, token),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def start(url, *args, token):
    return subprocess.Popen(
        [sys.executable, "-m", "duckpad", "run", *args],
        env=environment(url, token),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def tagged_job(instance, slug, files):
    app, tree, _, _, _ = instance
    projects = app.state.services.projects
    snapshot = projects.snapshot(tree["id"])
    snapshot = projects.write(tree["id"], snapshot["revision"], {**snapshot["files"], **files})
    projects.versioning.create_tag(tree["id"], slug, snapshot["commit"], "Accepted")
    test_jobs.create(instance, slug=slug, ref=slug)


def source(sql):
    return f"-- @output result\n{sql}"


def only_run(app):
    runs = app.state.services.store.all("run")
    assert len(runs) == 1, runs
    return runs[0]


def wait_for(predicate, message, timeout=20):
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        assert time.monotonic() < deadline, message
        time.sleep(0.05)
    return value


def test_success_waits_prints_progress_and_records_the_trigger(server, tmp_path):
    app, url, tokens = server
    token_file = tmp_path / "token"
    token_file.write_text(tokens["operator"] + "\n")
    result = duckpad_run(url, "daily", "--token-file", str(token_file))
    assert result.returncode == client.SUCCESS, result.stderr
    run = only_run(app)
    assert run["status"] == "success"
    assert run["external_trigger"] == {"source": "cli", "reference": None}
    assert run["requester"]["username"] == "operator" and run["requester"]["token_name"] == "Tests"
    lines = result.stdout.splitlines()
    assert lines[0].startswith(f"Run {run['id']} accepted: Job daily, tag v1 (")
    assert lines[0].endswith(", environment dev")
    assert any(line.endswith("] success: 1/1 nodes succeeded") for line in lines)
    assert "Node source (SQL template): success" in lines and "Outcome: success" in lines


def test_typed_partition_file_and_partial_failure_exit_code(server, instance, tmp_path):
    from test_partitions import bundle

    _, url, tokens = server
    project = bundle()
    project["flow"]["partitions"]["batch"]["execution"] = {"on_error": "continue"}
    project["flow"]["nodes"][3]["params"]["value"] = (
        "CASE WHEN {{ partition }} = 'b' THEN error('key failed') ELSE {{ partition.task }} END"
    )
    tagged_job(instance, "partitioned", bundle_to_files(project))
    result = duckpad_run(url, "partitioned", "--partitions", "all", token=tokens["operator"])
    assert result.returncode == client.PARTIAL_FAILURE, result.stdout + result.stderr
    assert "1/2 partitions complete, 1 failed" in result.stdout
    keys = tmp_path / "keys.json"
    keys.write_text('[{"type":"text","value":"a"}]')
    result = duckpad_run(url, "partitioned", "--partition-keys", str(keys), token=tokens["operator"])
    assert result.returncode == client.PARTIAL_FAILURE  # The collector still lacks b.
    incompatible = duckpad_run(
        url, "partitioned", "--partitions", "all", "--partition-keys", str(keys), token=tokens["operator"]
    )
    assert incompatible.returncode == client.REFUSED


def test_failed_exit_code(server, instance):
    _, url, tokens = server
    failing = source("SELECT error('Broken source') AS value;")
    tagged_job(instance, "broken", {"templates/source.sql": failing})
    result = duckpad_run(url, "broken", token=tokens["operator"])
    assert result.returncode == client.FAILED, result.stdout + result.stderr
    assert "Outcome: failed" in result.stdout and "Broken source" in result.stdout


def test_detach_prints_the_run_id_and_a_key_reattaches_to_its_run(server):
    app, url, tokens = server
    options = ("daily", "--source", "airflow", "--reference", "daily/scheduled-1")
    detached = duckpad_run(
        url, *options, "--detach", "--idempotency-key", "daily:1", token=tokens["operator"]
    )
    assert detached.returncode == client.SUCCESS, detached.stderr
    run = only_run(app)
    assert detached.stdout == run["id"] + "\n"
    assert run["external_trigger"] == {"source": "airflow", "reference": "daily/scheduled-1"}
    join_run(app.state.services.store, run["id"])
    again = duckpad_run(url, *options, "--idempotency-key", "daily:1", token=tokens["operator"])
    assert again.returncode == client.SUCCESS, again.stderr
    assert again.stdout.startswith(f"Run {run['id']} accepted")
    assert only_run(app)["id"] == run["id"]


def test_canceled_elsewhere_exits_3(server, monkeypatch):
    app, url, tokens = server
    _, release = test_automation.hold_execution(app, monkeypatch)
    try:
        process = start(url, "daily", token=tokens["operator"])
        run = wait_for(lambda: app.state.services.store.all("run"), "Run was not launched")[0]
        app.state.services.engine.cancel(run["id"])
        release.set()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        release.set()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert "Outcome: canceled" in stdout


def test_busy_job_exits_4_and_names_the_active_run(server, monkeypatch):
    app, url, tokens = server
    _, release = test_automation.hold_execution(app, monkeypatch)
    try:
        active = duckpad_run(url, "daily", "--detach", token=tokens["operator"])
        result = duckpad_run(url, "daily", token=tokens["operator"])
    finally:
        release.set()
    assert result.returncode == client.BUSY, result.stderr
    assert f"already running (run {active.stdout.strip()})" in result.stderr
    assert len(app.state.services.store.all("run")) == 1


@pytest.mark.parametrize(
    ("args", "token", "message"),
    [
        (("daily",), None, "set DUCKPAD_TOKEN or pass --token-file"),
        (("daily",), "dpk_unknown", "HTTP 401, unauthenticated"),
        (("daily",), "dpk_secret\nsecond line", "the token must be a Duckpad API token"),
        (("daily",), "dpo_secret", "the token must be a Duckpad API token"),
        (("daily",), "reader", "HTTP 403, forbidden"),
        (("missing",), "operator", "HTTP 404, job_not_found"),
        (("daily", "--source", "x" * 129), "operator", "HTTP 422, invalid_request"),
        (("daily", "--timeout", "soon"), "operator", "invalid duration 'soon'"),
        (("daily", "--token-file", "/nonexistent/token"), None, "cannot read the token file"),
        (("daily", "--server", "ftp://example.com"), "operator", "must be an http:// or https:// address"),
        (("daily", "--server", "http://duckpad.example"), "operator", "unencrypted to duckpad.example"),
        (("daily", "--server", "https://me:dpk_secret@duckpad.example"), "operator", "cannot contain"),
        (("daily", "--server", "https://duckpad.example/?token=dpk_secret"), "operator", "cannot contain"),
        ((), "operator", "name a Job, or a scenario with --scenario"),
        (("daily", "--scenario", "nightly"), "operator", "name a Job, or a scenario with --scenario"),
        (("daily", "--value", "amount=5"), "operator", "--value sets a launch value of a scenario"),
        (("--scenario", "nightly", "--value", "amount"), "operator", "invalid value 'amount'"),
        (("--scenario", "nightly", "--value", "a=1", "--value", "a=2"), "operator", "sets a more than once"),
        (("--scenario", "nightly", "--partitions", "all"), "operator", "partition options apply to Job"),
        (("--scenario", "missing"), "operator", "HTTP 404, scenario_not_found"),
    ],
)
def test_refused_requests_exit_5(server, args, token, message):
    app, url, tokens = server
    result = duckpad_run(url, *args, token=tokens.get(token, token))
    assert result.returncode == client.REFUSED, result.stdout + result.stderr
    assert message in result.stderr
    assert "Traceback" not in result.stderr and "dpk_secret" not in result.stderr
    assert app.state.services.store.all("run") == []
    assert app.state.services.store.all("scenario_run") == []


@pytest.mark.parametrize(
    ("server", "insecure"),
    [
        ("http://127.0.0.1:8765", False),
        ("http://localhost:8765/", False),
        ("http://[::1]:8765", False),
        ("https://duckpad.example/base", False),
        ("http://duckpad.internal:8765", True),
    ],
)
def test_loopback_https_or_insecure_servers_are_accepted(server, insecure):
    options = client.parser()
    args = options.parse_args(["daily", "--server", server, *(["--insecure"] if insecure else [])])
    assert server_address(options, args) == server.rstrip("/")


def test_timeout_cancels_waits_for_the_stop_and_exits_6(server, monkeypatch):
    app, url, tokens = server
    _, release = test_automation.hold_execution(app, monkeypatch)
    try:
        process = start(url, "daily", "--timeout", "1s", token=tokens["operator"])
        wait_for(lambda: only_run_status(app) == "canceling", "Timeout did not request cancellation")
        assert process.poll() is None, "The command must wait for the run to stop"
        release.set()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        release.set()
    assert process.returncode == client.TIMEOUT, stdout + stderr
    assert "Timeout of 0:00:01 reached: canceling run" in stderr
    assert "Outcome: canceled" in stdout
    assert only_run(app)["status"] == "canceled"


def test_a_run_that_finished_before_the_cancellation_keeps_its_outcome(capsys):
    class Finished:
        deadline = 0.0

        def call(self, method, path, **options):
            return "Outcome: success\n" if path.endswith("/log") else {"id": "run_1", "status": "success"}

    running = {"id": "run_1", "status": "running"}
    job = client.Job("daily")
    assert client.stop(Finished(), job, running, client.TIMEOUT, "Timeout reached") == client.SUCCESS
    assert "Outcome: success" in capsys.readouterr().out


def only_run_status(app):
    runs = app.state.services.store.all("run")
    return runs[0]["status"] if runs else None


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signals_cancel_wait_for_the_stop_and_exit_3(server, monkeypatch, signum):
    app, url, tokens = server
    entered, release = test_automation.hold_execution(app, monkeypatch)
    try:
        process = start(url, "daily", token=tokens["operator"])
        assert process.stdout is not None
        assert " accepted: " in process.stdout.readline()
        # Signal a held run: it stays canceling until released, unlike one stopped while preparing.
        assert entered.wait(10), "The run did not start"
        process.send_signal(signum)
        wait_for(lambda: only_run_status(app) == "canceling", "Signal did not request cancellation")
        assert process.poll() is None, "The command must wait for the run to stop"
        release.set()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        release.set()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert f"Received {signal.Signals(signum).name}: canceling run" in stderr
    assert "Outcome: canceled" in stdout and "Traceback" not in stderr
    assert only_run(app)["status"] == "canceled"


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_during_the_launch_request_cancels_the_accepted_run(server, monkeypatch, signum):
    app, url, tokens = server
    _, release = test_automation.hold_execution(app, monkeypatch)
    jobs, launching, admit = app.state.jobs, threading.Event(), threading.Event()
    launch = jobs.launch

    def slow_launch(*args, **options):
        launching.set()
        assert admit.wait(20), "Test did not admit the launch"
        return launch(*args, **options)

    monkeypatch.setattr(jobs, "launch", slow_launch)
    try:
        process = start(url, "daily", token=tokens["operator"])
        assert launching.wait(20), "The launch did not reach Duckpad"
        process.send_signal(signum)
        time.sleep(0.5)
        admit.set()
        wait_for(lambda: only_run_status(app) == "canceling", "Signal did not cancel the accepted run")
        release.set()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        admit.set()
        release.set()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert "Outcome: canceled" in stdout and "Traceback" not in stderr
    assert only_run(app)["status"] == "canceled"


def test_a_second_signal_during_the_launch_request_stops_waiting(server, monkeypatch):
    app, url, tokens = server
    jobs, launching, admit = app.state.jobs, threading.Event(), threading.Event()
    launch = jobs.launch

    def slow_launch(*args, **options):
        launching.set()
        assert admit.wait(20), "Test did not admit the launch"
        return launch(*args, **options)

    monkeypatch.setattr(jobs, "launch", slow_launch)
    try:
        process = start(url, "daily", token=tokens["operator"])
        assert launching.wait(20), "The launch did not reach Duckpad"
        process.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
    finally:
        admit.set()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert "Received SIGINT before Duckpad confirmed the launch" in stderr
    assert "Traceback" not in stderr


def scenario(instance, slug, steps, parameters=()):
    app, tree, _, _, _ = instance
    data = NewScenario(
        slug=slug, name=slug.title(), steps=[{"job": job} for job in steps], parameters=parameters
    )
    return app.state.scenarios.create(tree["project"], data)


def only_scenario_run(app):
    runs = app.state.services.store.all("scenario_run")
    assert len(runs) == 1, runs
    return runs[0]


def scenario_status(app):
    runs = app.state.services.store.all("scenario_run")
    return runs[0]["status"] if runs else None


def test_a_scenario_runs_its_steps_with_launch_values_and_exits_with_its_outcome(server, instance):
    app, url, tokens = server
    _, tree, _, _, _ = instance
    flow = {
        "id": tree["project"],
        "name": "Jobs",
        "nodes": [{"id": "source", "template": "source", "params": {"amount": {"$var": "amount"}}}],
        "edges": [],
    }
    tagged_job(
        instance,
        "measured",
        {
            "flow.json": json.dumps(flow),
            "templates/source.sql": "-- @param amount: number = 0\n-- @output result\nSELECT {{ amount }} AS value;",
            "variables.json": json.dumps({"amount": {"type": "number", "default": 1}}),
        },
    )
    tagged_job(instance, "broken", {"templates/source.sql": source("SELECT error('Broken step') AS value;")})
    scenario(instance, "nightly", ("measured", "daily"), parameters=["amount"])
    scenario(instance, "failing", ("broken",))
    options = ("--source", "airflow", "--reference", "nightly/1")
    result = duckpad_run(
        url, "--scenario", "nightly", "--value", "amount=5", *options, token=tokens["operator"]
    )
    assert result.returncode == client.SUCCESS, result.stdout + result.stderr
    run = only_scenario_run(app)
    assert run["status"] == "success" and run["parameters"] == {"amount": 5}
    assert run["trigger"] == {"source": "api", "client": "airflow", "reference": "nightly/1"}
    assert run["requester"]["username"] == "operator" and run["requester"]["token_name"] == "Tests"
    lines = result.stdout.splitlines()
    assert lines[0] == f"Scenario run {run['id']} accepted: scenario nightly, steps measured, daily"
    measured, daily = (step["run"] for step in run["steps"])
    assert (
        f"Step measured: success (run {measured})" in lines and f"Step daily: success (run {daily})" in lines
    )
    assert "Node source (SQL template): success" in lines and lines[-1] == "Outcome: success"
    assert app.state.services.store.get("run", measured)["variables"]["amount"]["value"] == 5
    result = duckpad_run(url, "--scenario", "failing", token=tokens["operator"])
    assert result.returncode == client.FAILED, result.stdout + result.stderr
    assert "Broken step" in result.stdout and result.stdout.splitlines()[-1] == "Outcome: failed"
    refused = duckpad_run(url, "--scenario", "nightly", "--value", 'amount="five"', token=tokens["operator"])
    assert refused.returncode == client.REFUSED and "HTTP 422, invalid_request" in refused.stderr
    reader = duckpad_run(url, "--scenario", "nightly", token=tokens["reader"])
    assert reader.returncode == client.REFUSED and "HTTP 403, forbidden" in reader.stderr


def test_a_busy_scenario_exits_4_and_a_signal_cancels_the_running_one(server, instance, monkeypatch):
    app, url, tokens = server
    scenario(instance, "nightly", ("daily",))
    entered, release = test_automation.hold_execution(app, monkeypatch)
    try:
        process = start(url, "--scenario", "nightly", token=tokens["operator"])
        assert process.stdout is not None
        assert " accepted: scenario nightly" in process.stdout.readline()
        assert entered.wait(10), "The step did not start"
        busy = duckpad_run(url, "--scenario", "nightly", token=tokens["operator"])
        assert busy.returncode == client.BUSY, busy.stdout + busy.stderr
        run = only_scenario_run(app)
        assert f"Scenario nightly is already running (run {run['id']})" in busy.stderr
        process.send_signal(signal.SIGTERM)
        wait_for(lambda: scenario_status(app) == "canceling", "Signal did not request cancellation")
        assert process.poll() is None, "The command must wait for the scenario run to stop"
        release.set()
        stdout, stderr = process.communicate(timeout=60)
    finally:
        release.set()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert f"Received SIGTERM: canceling run {run['id']}" in stderr
    assert "Step daily: canceled" in stdout and "Outcome: canceled" in stdout
    assert only_scenario_run(app)["status"] == "canceled"


def test_a_scenario_timeout_cancels_it_and_exits_6(server, instance, monkeypatch):
    app, url, tokens = server
    scenario(instance, "nightly", ("daily",))
    _, release = test_automation.hold_execution(app, monkeypatch)
    try:
        process = start(url, "--scenario", "nightly", "--timeout", "1s", token=tokens["operator"])
        wait_for(lambda: scenario_status(app) == "canceling", "Timeout did not request cancellation")
        release.set()
        stdout, stderr = process.communicate(timeout=60)
    finally:
        release.set()
    assert process.returncode == client.TIMEOUT, stdout + stderr
    assert "Timeout of 0:00:01 reached: canceling run" in stderr and "Outcome: canceled" in stdout


class Proxy:
    """Forwards HTTP requests to the test server, losing the first launch response or everything after it."""

    def __init__(self, url, *, lose_launch=False, cut_after_launch=False):
        host, port = url.removeprefix("http://").split(":")
        self.upstream = (host, int(port))
        self.lose_launch, self.cut_after_launch = lose_launch, cut_after_launch
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.launches = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.forward, args=(connection,), daemon=True).start()

    def forward(self, connection):
        with connection:
            if self.cut_after_launch and self.launches:
                return
            request = self.read_request(connection)
            with socket.create_connection(self.upstream) as upstream:
                upstream.sendall(request)
                response = b"".join(iter(lambda: upstream.recv(65536), b""))
            head = request.partition(b"\r\n\r\n")[0].decode()
            if head.startswith("POST /api/v1/jobs/"):
                key = next(line for line in head.splitlines() if line.lower().startswith("idempotency-key:"))
                self.launches.append(key.partition(":")[2].strip())
                if self.lose_launch and len(self.launches) == 1:
                    return
            connection.sendall(response)

    @staticmethod
    def read_request(connection):
        data = b""
        while b"\r\n\r\n" not in data:
            data += connection.recv(65536)
        head, _, body = data.partition(b"\r\n\r\n")
        length = next(
            (
                int(line.split(b":")[1])
                for line in head.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            ),
            0,
        )
        while len(body) < length:
            body += connection.recv(65536)
        return head + b"\r\n\r\n" + body

    def close(self):
        self.listener.close()


def test_lost_launch_response_is_retried_with_the_same_key(server):
    app, url, tokens = server
    proxy = Proxy(url, lose_launch=True)
    try:
        result = duckpad_run(proxy.url, "daily", token=tokens["operator"])
    finally:
        proxy.close()
    assert result.returncode == client.SUCCESS, result.stdout + result.stderr
    assert len(proxy.launches) == 2 and proxy.launches[0] == proxy.launches[1]
    assert proxy.launches[0].startswith("duckpad-run-")
    assert "Duckpad is unreachable" in result.stderr and "retrying in 1 s" in result.stderr
    assert only_run(app)["status"] == "success"


def test_a_signal_between_launch_attempts_cancels_the_run_a_lost_response_accepted(server, monkeypatch):
    app, url, tokens = server
    _, release = test_automation.hold_execution(app, monkeypatch)
    proxy = Proxy(url, lose_launch=True)
    try:
        process = start(proxy.url, "daily", token=tokens["operator"])
        assert process.stderr is not None
        assert "retrying in 1 s" in process.stderr.readline()
        process.send_signal(signal.SIGTERM)
        wait_for(lambda: only_run_status(app) == "canceling", "Signal did not cancel the accepted run")
        release.set()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        release.set()
        proxy.close()
    assert process.returncode == client.CANCELED, stdout + stderr
    assert len(proxy.launches) == 2 and proxy.launches[0] == proxy.launches[1]
    assert only_run(app)["status"] == "canceled"


def test_unreachable_server_exits_7(monkeypatch, capsys):
    monkeypatch.setattr(client, "RETRY_SECONDS", 1.5)
    monkeypatch.setenv("DUCKPAD_TOKEN", "dpk_test")
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    assert client.main(["daily", "--server", f"http://127.0.0.1:{port}"]) == client.UNREACHABLE
    stderr = capsys.readouterr().err
    assert "retrying in 1 s" in stderr and f"Cannot reach Duckpad at http://127.0.0.1:{port}" in stderr


def test_lost_contact_while_waiting_exits_7(server, monkeypatch, capsys):
    app, url, tokens = server
    monkeypatch.setattr(client, "RETRY_SECONDS", 1.5)
    monkeypatch.setenv("DUCKPAD_TOKEN", tokens["operator"])
    _, release = test_automation.hold_execution(app, monkeypatch)
    proxy = Proxy(url, cut_after_launch=True)
    try:
        assert client.main(["daily", "--server", proxy.url]) == client.UNREACHABLE
    finally:
        proxy.close()
        release.set()
    run = only_run(app)
    assert f"run {run['id']} may still be running" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("90", 90), ("45s", 45), ("90m", 5400), ("2h", 7200), ("1h30m", 5400), ("1d", 86400)],
)
def test_durations(text, seconds):
    assert client.duration(text) == seconds


@pytest.mark.parametrize("text", ["", "0", "0m", "2x", "h", "1.5h", "-1m"])
def test_invalid_durations(text):
    with pytest.raises(Exception, match="invalid duration"):
        client.duration(text)


def test_run_loads_neither_duckdb_nor_the_server():
    code = (
        "import sys\n"
        "from duckpad import cli\n"
        "sys.argv = ['duckpad', 'run', '--help']\n"
        "try:\n"
        "    cli.main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "heavy = {'duckdb', 'fastapi', 'uvicorn', 'sqlalchemy', 'pydantic', 'filelock', 'duckpad.app'}\n"
        "print(sorted(heavy & set(sys.modules)))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "[]"
    assert "Exit codes: 0 success" in result.stdout
