"""`duckpad run`: launch a Job or a scenario through the automation API v1, wait for its outcome and
exit with a code schedulers act on.

The module uses only the standard library and imports neither DuckDB nor the server, so the command
starts quickly and can later move to a separate lightweight package.
"""

import argparse
import http.client
import json
import re
import signal
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta
from pathlib import Path

from . import __version__
from .client_options import (
    BUSY,
    CANCELED,
    FAILED,
    PARTIAL_FAILURE,
    REFUSED,
    RUN_EXIT_CODES,
    SUCCESS,
    TIMEOUT,
    UNREACHABLE,
    Parser,
    add_server_options,
    api_token,
    server_address,
)

POLL_SECONDS = 10  # Server-side wait per request: progress appears at least this often.
REQUEST_SECONDS = 30  # Socket timeout on top of the server-side wait.
RETRY_SECONDS = 120  # How long an unreachable or unavailable server is retried.
STOP_SECONDS = 120  # How long a canceled run is given to stop.
DURATION = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")
JOB_OUTCOMES = {
    "success": SUCCESS,
    "failed": FAILED,
    "partial_failure": PARTIAL_FAILURE,
    "canceled": CANCELED,
    "interrupted": CANCELED,
}
# Scenarios have no partial failure: a failed step fails the run.
SCENARIO_OUTCOMES = {
    "success": SUCCESS,
    "failed": FAILED,
    "canceled": CANCELED,
    "interrupted": CANCELED,
    "rejected": FAILED,
    "missed": FAILED,
}


class Exit(Exception):
    """End the command with an exit code and a message on standard error."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Stop(Exception):
    """Raised by SIGINT and SIGTERM handlers, including during a blocking request."""

    def __init__(self, signum):
        super().__init__(signal.Signals(signum).name)


class Interrupts:
    """SIGINT and SIGTERM handler: raise Stop, except for a first signal while `holding`, which is kept."""

    def __init__(self):
        self.holding, self.received = False, None

    def __call__(self, signum, frame):
        if self.holding and self.received is None:
            self.received = Stop(signum)
            return
        raise Stop(signum)


class Unreachable(Exception):
    pass


class Refused(Exception):
    def __init__(self, status, message, detail):
        super().__init__(message)
        self.status, self.detail = status, detail


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Following a redirect would resend the bearer token, possibly to another host.
        return None


def duration(text):
    match = DURATION.fullmatch(text)
    if text.isdigit():
        seconds = int(text)
    elif text and match:
        days, hours, minutes, rest = (int(group or 0) for group in match.groups())
        seconds = ((days * 24 + hours) * 60 + minutes) * 60 + rest
    else:
        seconds = 0
    if seconds <= 0:
        raise argparse.ArgumentTypeError(f"invalid duration {text!r}; use for example 90m, 2h or 1h30m")
    return seconds


def launch_value(text):
    """`NAME=JSON`: a scenario's launch value, typed like its variable."""
    name, separator, value = text.partition("=")
    try:
        if not name or not separator:
            raise ValueError
        return name, json.loads(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid value {text!r}; use NAME=JSON, for example amount=5 or region='\"EU\"'"
        ) from None


def parser():
    parser = Parser(
        prog="duckpad run",
        description="Launch a Duckpad Job or scenario, wait for its outcome and exit with a code "
        "schedulers act on.",
        epilog=RUN_EXIT_CODES,
    )
    parser.add_argument("job", metavar="JOB", nargs="?", help="Job to launch")
    parser.add_argument("--scenario", metavar="SCENARIO", help="Scenario to launch instead of a Job")
    parser.add_argument(
        "--value",
        type=launch_value,
        action="append",
        default=[],
        metavar="NAME=JSON",
        help="Launch value of the scenario, repeatable, such as amount=5 or region='\"EU\"'",
    )
    add_server_options(parser)
    parser.add_argument(
        "--detach", action="store_true", help="Print the run ID once accepted, without waiting"
    )
    parser.add_argument(
        "--timeout", type=duration, help="Cancel the run after this duration, such as 90m or 2h"
    )
    parser.add_argument("--source", default="cli", help="Trigger source recorded on the run (default: cli)")
    parser.add_argument(
        "--reference", help="Trigger reference recorded on the run, such as a scheduler run ID"
    )
    parser.add_argument(
        "--idempotency-key",
        help="Launch key: retrying with the same key returns the same run (default: one per invocation)",
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--partitions", choices=("all", "failed", "missing"), help="Keys to run (default: all)"
    )
    selection.add_argument(
        "--partition-keys", type=Path, metavar="FILE", help="JSON array of typed partition keys"
    )
    parser.add_argument(
        "--partition-parallelism", type=int, help="Maximum concurrent keys within the SQL session budget"
    )
    parser.add_argument(
        "--partition-on-error", choices=("stop", "continue"), help="Override the partition failure policy"
    )
    return parser


def checked(parser, args):
    """Refuse option combinations that argparse cannot express."""
    if (args.job is None) == (args.scenario is None):
        parser.error("name a Job, or a scenario with --scenario")
    if args.job is not None and args.value:
        parser.error("--value sets a launch value of a scenario")
    partitioned = (args.partitions, args.partition_keys, args.partition_parallelism, args.partition_on_error)
    if args.scenario is not None and any(option is not None for option in partitioned):
        parser.error("partition options apply to Job launches")
    names = [name for name, _ in args.value]
    if duplicate := next((name for name in names if names.count(name) > 1), None):
        parser.error(f"--value sets {duplicate} more than once")
    return args


class Api:
    def __init__(self, server, token, deadline, interrupts=None):
        self.server, self.deadline = server, deadline
        self.interrupts = interrupts or Interrupts()
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": f"duckpad-run/{__version__}",
        }
        self.opener = urllib.request.build_opener(NoRedirects)
        # Whether a failed attempt sent its whole request, which Duckpad may then have accepted.
        self.delivered = False

    def call(self, method, path, body=None, headers=None, wait=0.0, text=False, hold=False):
        """Retry network errors and 5xx responses: every request this client sends is idempotent.

        With `hold`, a first signal lets the attempt in flight end, then raises Stop instead of a retry.
        """
        data = None if body is None else json.dumps(body).encode()
        headers = {**self.headers, **(headers or {})}
        if data is not None:
            headers["Content-Type"] = "application/json"
        give_up, delay = None, 1
        while True:
            request = urllib.request.Request(self.server + "/api/v1" + path, data, headers, method=method)
            self.interrupts.holding = hold
            try:
                with self.opener.open(request, timeout=wait + REQUEST_SECONDS) as response:
                    payload = response.read().decode()
                    if text:
                        return payload
                    if response.headers.get_content_type() != "application/json":
                        raise ValueError(f"{response.headers.get_content_type()} instead of JSON")
                    return json.loads(payload)
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    raise self.refused(error) from None
                problem, self.delivered = f"HTTP {error.code}", True
            except urllib.error.URLError as error:
                # Connecting or sending failed, so Duckpad did not receive the request.
                if isinstance(error.reason, ssl.SSLCertVerificationError):
                    raise Unreachable(str(error.reason)) from None
                problem = str(error.reason)
            except (OSError, http.client.HTTPException) as error:
                problem, self.delivered = str(error) or type(error).__name__, True
            except ValueError as error:
                raise Unreachable(f"unexpected response from {self.server}: {error}") from None
            finally:
                self.interrupts.holding = False
            if hold and self.interrupts.received:
                raise self.interrupts.received
            now = time.monotonic()
            give_up = give_up or now + RETRY_SECONDS
            if now + delay > min(give_up, self.deadline):
                raise Unreachable(problem)
            print(f"Duckpad is unreachable ({problem}); retrying in {delay} s", file=sys.stderr, flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 15)

    @staticmethod
    def refused(error):
        try:
            payload = json.loads(error.read())
            message, detail = payload["error"], payload.get("detail") or {}
        except (ValueError, KeyError, TypeError):
            message, detail = error.reason, {}
        if 300 <= error.code < 400:
            message = f"redirects to {error.headers.get('Location')}; use the final address as the server"
            detail = {"code": "redirect"}
        return Refused(error.code, str(message), detail if isinstance(detail, dict) else {})


class Job:
    """A Job launch, followed through `/runs`."""

    label = "Job"
    runs = "/runs/"
    active = ("preparing", "running", "canceling")
    outcomes = JOB_OUTCOMES

    def __init__(self, slug):
        self.name, self.launch = slug, f"/jobs/{urllib.parse.quote(slug, safe='')}/runs"

    @staticmethod
    def accepted(run):
        version = (
            f"tag {run['tag']} ({run['commit'][:7]})" if run.get("tag") else f"commit {run['commit'][:7]}"
        )
        return f"Run {run['id']} accepted: Job {run['job']}, {version}, environment {run['environment']}"

    @staticmethod
    def progress(run):
        nodes = run["nodes"]
        counts = [f"{nodes['success']}/{nodes['total']} nodes succeeded"]
        counts += [
            f"{nodes[status]} {status}"
            for status in ("running", "failed", "blocked", "canceled", "interrupted")
            if nodes.get(status)
        ]
        if partitions := run.get("partitions"):
            counts.append(
                f"{partitions['phase']}: {partitions['completed']}/{partitions['selected']} partitions "
                f"complete, {partitions['failed']} failed"
            )
            if partitions.get("reason"):
                counts.append(partitions["reason"])
        return f"{run['status']}: " + ", ".join(counts)

    @staticmethod
    def finish(api, run):
        """Print the run's text log, whose failure must not hide the outcome."""
        log(api, run["id"])


class Scenario:
    """A scenario launch, followed through `/scenario-runs`; each step is a Job run."""

    label = "Scenario"
    runs = "/scenario-runs/"
    active = ("running", "canceling")
    outcomes = SCENARIO_OUTCOMES

    def __init__(self, slug):
        self.name, self.launch = slug, f"/scenarios/{urllib.parse.quote(slug, safe='')}/runs"

    @staticmethod
    def accepted(run):
        jobs = ", ".join(step["job"] for step in run["steps"])
        return f"Scenario run {run['id']} accepted: scenario {run['scenario']}, steps {jobs}"

    @staticmethod
    def progress(run):
        return f"{run['status']}: " + ", ".join(f"{step['job']} {step['status']}" for step in run["steps"])

    @staticmethod
    def finish(api, run):
        """Print the log of each step's Job run, then each step's outcome."""
        for step in run["steps"]:
            if step["run"]:
                log(api, step["run"])
        for step in run["steps"]:
            run_id = f" (run {step['run']})" if step["run"] else ""
            error = f": {step['error']}" if step["error"] else ""
            print(f"Step {step['job']}: {step['status']}{run_id}{error}", flush=True)
        if run["error"]:
            print(f"Error: {run['error']}", flush=True)
        print(f"Outcome: {run['status']}", flush=True)


def log(api, run_id):
    """Print a Job run's text log; failing to read it must not hide the outcome."""
    try:
        print(api.call("GET", f"/runs/{run_id}/log", text=True), end="", flush=True)
    except (Unreachable, Refused, Stop) as error:
        print(f"Cannot read the log of run {run_id}: {error}", file=sys.stderr, flush=True)


def stop(api, target, run, code, reason):
    """Request cancellation and wait for the run to stop; a second signal stops waiting."""
    print(f"{reason}: canceling run {run['id']}", file=sys.stderr, flush=True)
    api.deadline = time.monotonic() + STOP_SECONDS
    path = target.runs + run["id"]
    try:
        run = api.call("POST", path + "/cancel")
        while run["status"] in target.active and (remaining := api.deadline - time.monotonic()) > 0:
            wait = round(min(POLL_SECONDS, remaining), 1)
            run = api.call("GET", f"{path}?wait={wait}", wait=wait)
    except (Unreachable, Refused) as error:
        raise Exit(code, f"Cannot confirm the cancellation of run {run['id']}: {error}") from None
    except Stop:
        raise Exit(code, f"Stopped waiting; run {run['id']} is still {run['status']}") from None
    if run["status"] in target.active:
        raise Exit(code, f"Run {run['id']} is still {run['status']} after {STOP_SECONDS} s")
    target.finish(api, run)
    # A run that finished before the cancellation reached it keeps its own outcome.
    return code if run["status"] in ("canceled", "interrupted") else target.outcomes[run["status"]]


def accepted(api, target, body, key, signal_name):
    """The run of a launch stopped before its answer: Duckpad returns it to the same idempotency key."""
    if not api.delivered:
        raise Exit(CANCELED, f"Received {signal_name} before Duckpad received the launch; no run started")
    print(
        f"Received {signal_name} before Duckpad confirmed the launch: asking for its run",
        file=sys.stderr,
        flush=True,
    )
    api.deadline = time.monotonic() + STOP_SECONDS
    try:
        return api.call("POST", target.launch, body, {"Idempotency-Key": key})
    except (Unreachable, Refused, Stop) as error:
        raise Exit(
            CANCELED,
            f"Cannot tell whether Duckpad accepted the launch ({error}). If it was accepted, the run "
            f"continues; its idempotency key is {key}",
        ) from None


def launch_body(args):
    trigger = {"source": args.source}
    if args.reference is not None:
        trigger["reference"] = args.reference
    body = {"trigger": trigger}
    if args.scenario is not None:
        body["parameters"] = dict(args.value)
        return body
    if args.partitions:
        body["partitions"] = {"mode": args.partitions}
    elif args.partition_keys:
        try:
            keys = json.loads(args.partition_keys.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise Exit(REFUSED, f"Cannot read partition keys: {error}") from error
        if not isinstance(keys, list):
            raise Exit(REFUSED, "Partition keys must be a typed JSON array")
        body["partitions"] = {"mode": "selected", "keys": keys}
    policy = {
        key: value
        for key, value in (("parallelism", args.partition_parallelism), ("on_error", args.partition_on_error))
        if value is not None
    }
    if policy:
        body["partition_execution"] = policy
    return body


def launch(args, server, token, interrupts=None):
    started = time.monotonic()
    deadline = started + args.timeout if args.timeout else float("inf")
    api = Api(server, token, deadline, interrupts)
    target = Scenario(args.scenario) if args.scenario is not None else Job(args.job)
    key = args.idempotency_key or f"duckpad-run-{uuid.uuid4()}"
    body = launch_body(args)
    try:
        # A signal meanwhile waits for Duckpad's answer, so that an accepted run can be canceled.
        run = api.call("POST", target.launch, body, {"Idempotency-Key": key}, hold=True)
    except Stop as signal_name:
        if api.interrupts.received not in (None, signal_name):
            # A second signal stops waiting for Duckpad's answer.
            raise Exit(
                CANCELED,
                f"Received {signal_name} before Duckpad confirmed the launch. If it was accepted, the run "
                f"continues; its idempotency key is {key}",
            ) from None
        run = accepted(api, target, body, key, signal_name)
        return stop(api, target, run, CANCELED, f"Received {signal_name}")
    if api.interrupts.received:
        return stop(api, target, run, CANCELED, f"Received {api.interrupts.received}")
    if args.detach:
        print(run["id"], flush=True)
        return SUCCESS
    shown = None
    try:
        print(target.accepted(run), flush=True)
        while True:
            if (line := target.progress(run)) != shown:
                print(f"[{timedelta(seconds=round(time.monotonic() - started))}] {line}", flush=True)
                shown = line
            if run["status"] not in target.active:
                break
            if (remaining := deadline - time.monotonic()) <= 0:
                timeout = timedelta(seconds=args.timeout)
                return stop(api, target, run, TIMEOUT, f"Timeout of {timeout} reached")
            wait = round(min(POLL_SECONDS, remaining), 1)
            try:
                run = api.call("GET", f"{target.runs}{run['id']}?wait={wait}", wait=wait)
            except Unreachable as error:
                if time.monotonic() < deadline:
                    raise Exit(
                        UNREACHABLE,
                        f"Lost contact with Duckpad ({error}); run {run['id']} may still be running",
                    ) from None
    except Stop as signal_name:
        return stop(api, target, run, CANCELED, f"Received {signal_name}")
    target.finish(api, run)
    return target.outcomes[run["status"]]


def busy(args, detail):
    """Why a launch is refused while something runs: the scenario itself, or one of its Jobs."""
    if detail.get("code") == "scenario_busy":
        return f"Scenario {args.scenario} is already running (run {detail.get('run')}); retry later"
    if args.scenario is not None:
        return f"A Job of scenario {args.scenario} is already running (run {detail.get('run')}); retry later"
    return f"Job {args.job} is already running (run {detail.get('run')}); retry later"


def main(argv=None):
    options = parser()
    args = checked(options, options.parse_args(argv))
    server = server_address(options, args)
    token = api_token(options, args)
    interrupts = Interrupts()
    handlers = {name: signal.signal(name, interrupts) for name in (signal.SIGINT, signal.SIGTERM)}
    try:
        return launch(args, server, token, interrupts)
    except Exit as error:
        print(error, file=sys.stderr, flush=True)
        return error.code
    except Stop as signal_name:
        print(f"Received {signal_name}", file=sys.stderr, flush=True)
        return CANCELED
    except Unreachable as error:
        print(f"Cannot reach Duckpad at {server}: {error}", file=sys.stderr, flush=True)
        return UNREACHABLE
    except Refused as error:
        if error.detail.get("code") in ("job_busy", "scenario_busy"):
            print(busy(args, error.detail), file=sys.stderr)
            return BUSY
        code = error.detail.get("code", "error")
        print(f"Duckpad refused the request (HTTP {error.status}, {code}): {error}", file=sys.stderr)
        return REFUSED
    finally:
        for name, handler in handlers.items():
            signal.signal(name, handler)
