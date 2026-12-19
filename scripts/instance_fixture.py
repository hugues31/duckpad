"""Record the upgrade-test fixture of a release: a populated instance and what it holds.

Run it with the code of the release being recorded and this checkout's environment. In the
release pull request, the checkout is that code; for a release already tagged, use its tag:

    git worktree add --detach "$TMPDIR/release" v<version>
    PYTHONPATH="$TMPDIR/release/src" .venv/bin/python scripts/instance_fixture.py \
        tests/fixtures/instances/<version>
    git worktree remove "$TMPDIR/release"

The script prints the version and location of the Duckpad it imports: check them. It fills a
new instance through Duckpad's API, as people and agents would, then archives the stopped
instance with that release's `duckpad backup`. The destination receives:

- `backup.tar.gz`: the archive. Upgrade tests unpack it as an instance directory, and
  restore it as a backup.
- `instance.json`: the passwords, tokens and identifiers that the tests sign in with and
  look up. They open nothing outside this fixture.

It may only use the API of the release it records; update it when a release changes one of
these calls. The instance is created in a temporary directory, whose path the archive keeps:
tests move the instance to their own directory. Its master key is fixed and stays in the
instance directory, so the archive holds it.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

BASE = "https://duckpad.test"
MCP = BASE + "/api/agent/mcp"
REDIRECT = "https://agent.example.invalid/callback"
ADMIN_PASSWORD = "upgrade-admin-password"
MEMBER_PASSWORD = "upgrade-member-password"
CONNECTION_PASSWORD = "upgrade-connection-password"
ASSISTANT_KEY = "upgrade-assistant-key"
ORDERS = "-- @output result\nSELECT range AS id, range * 10 AS amount FROM range(5);\n"
TOTAL = (
    "-- @input input\n-- @param factor: number = 1\n-- @output result\n"
    "SELECT sum(amount) * {{ factor }} AS total FROM {{ input }};\n"
)


def checked(response, status=200):
    if response.status_code != status:
        raise SystemExit(
            f"{response.request.method} {response.request.url}: {response.status_code} {response.text}"
        )
    return response.json()


def succeeded(read, timeout=60):
    """Poll a run or scenario run until it ends: every run of the fixture must succeed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = read()
        if record.get("finished"):
            if record["status"] != "success":
                raise SystemExit(f"Run ended with {record['status']}: {json.dumps(record)[:2000]}")
            return record
        time.sleep(0.2)
    raise SystemExit("Run did not finish in time")


async def assistant_reply(messages, info):
    yield "The flow sums five orders."


class Recorder:
    """Fill an instance through its API, keeping what the upgrade tests look up."""

    def __init__(self, app, admin, member):
        self.app, self.admin, self.member = app, admin, member
        self.facts = {}

    def tool(self, name, **arguments):
        """Call an agent tool with the member's agent token."""
        headers = {"Authorization": "Bearer " + self.facts["tokens"]["agent"]}
        response = checked(self.admin.post("/api/agent/tools/" + name, headers=headers, json=arguments))
        if not response["ok"]:
            raise SystemExit(f"{name}: {response}")
        return response["result"]

    def run(self, path, data, status):
        run = checked(self.admin.post(path, json=data), status)
        succeeded(lambda: checked(self.admin.get(f"/api/runs/{run['id']}")))
        return run["id"]

    def accounts(self):
        admin, member = self.admin, self.member
        token = self.app.state.auth.setup_token
        checked(admin.post("/api/setup", json={"token": token, "password": ADMIN_PASSWORD}))
        people = {
            "member": checked(
                admin.post("/api/users", json={"username": "member", "password": MEMBER_PASSWORD})
            ),
            "service": checked(
                admin.post(
                    "/api/users", json={"username": "robot", "service": True, "description": "Nightly"}
                )
            ),
        }
        checked(member.post("/api/login", json={"username": "member", "password": MEMBER_PASSWORD}))
        # Single sign-on stays off, so no provider is reached: the account comes from a verified sign-in.
        checked(
            admin.put(
                "/api/sso",
                json={
                    "issuer": "https://idp.example.invalid",
                    "client_id": "duckpad",
                    "client_secret": "upgrade-oidc-secret",
                    "public_url": BASE,
                },
            )
        )
        oidc = self.app.state.oidc
        oidc.create_session(oidc.settings(), {"sub": "sso-subject", "preferred_username": "sso.person"})
        sso = next(user for user in checked(admin.get("/api/users")) if user.get("auth_method") == "oidc")
        service = people["service"]["id"]
        self.facts["accounts"] = {
            "admin": {"username": "admin", "password": ADMIN_PASSWORD},
            "member": {"username": "member", "password": MEMBER_PASSWORD, "id": people["member"]["id"]},
            "service": {"username": "robot", "id": service},
            "sso": {"username": sso["username"], "id": sso["id"]},
        }
        self.facts["tokens"] = {
            "full": checked(admin.post("/api/api-tokens", json={"name": "Admin scripts"}))["token"],
            "agent": checked(member.post("/api/api-tokens", json={"name": "Agent", "scope": "agent"}))[
                "token"
            ],
            "service": checked(admin.post(f"/api/users/{service}/api-tokens", json={"name": "Scheduler"}))[
                "token"
            ],
        }

    def project(self):
        admin, accounts = self.admin, self.facts["accounts"]
        tree = checked(admin.post("/api/projects", json={"name": "Upgrade fixture"}))
        project, worktree = tree["project"], tree["id"]
        checked(
            admin.put(f"/api/projects/{project}/members/{accounts['member']['id']}", json={"role": "editor"})
        )
        checked(
            admin.put(
                f"/api/projects/{project}/members/{accounts['service']['id']}", json={"role": "operator"}
            )
        )
        self.facts["project"] = {"id": project, "worktree": worktree, "nodes": ["orders", "total"]}
        self.tool(
            "edit_flow",
            worktree=worktree,
            revision=self.tool("validate_project", worktree=worktree)["revision"],
            nodes=[
                {"operation": "add", "id": "orders", "sql": ORDERS},
                {"operation": "add", "id": "total", "sql": TOTAL, "params": {"factor": 2}},
            ],
            edges=[{"operation": "connect", "id": "input", "source": "orders", "target": "total"}],
        )
        manual = self.run(f"/api/worktrees/{worktree}/runs", {"environment": "dev"}, 200)
        branch = checked(admin.post(f"/api/worktrees/{worktree}/branches", json={"name": "feature/rework"}))
        self.facts["project"]["branch"] = branch["id"]
        self.facts["runs"] = {"manual": manual}

    def automation(self):
        """A Job on a tag, launched with the service account's token, and a scenario running it."""
        admin, project = self.admin, self.facts["project"]
        commit = checked(admin.get(f"/api/worktrees/{project['worktree']}"))["commit"]
        checked(
            admin.post(
                f"/api/worktrees/{project['worktree']}/git/tags", json={"name": "v1", "commit": commit}
            ),
            201,
        )
        job = {
            "slug": "nightly",
            "name": "Nightly",
            "environment": "prod",
            "target": {"kind": "tag", "ref": "v1"},
        }
        checked(admin.post(f"/api/projects/{project['id']}/jobs", json=job), 201)
        service = {"Authorization": "Bearer " + self.facts["tokens"]["service"]}
        job_run = checked(admin.post("/api/jobs/nightly/runs", headers=service, json={}), 202)
        succeeded(lambda: checked(admin.get(f"/api/runs/{job_run['id']}")))
        scenario = {
            "slug": "daily",
            "name": "Daily",
            "steps": [{"job": "nightly"}],
            "schedules": [{"cron": "0 6 * * *", "timezone": "Europe/Paris"}],
        }
        checked(admin.post(f"/api/projects/{project['id']}/scenarios", json=scenario), 201)
        launched = checked(admin.post("/api/scenarios/daily/runs", json={"confirmed": True}), 202)
        succeeded(
            lambda: next(
                run for run in checked(admin.get("/api/scenarios/daily/runs")) if run["id"] == launched["id"]
            )
        )
        self.facts["runs"]["job"] = job_run["id"]
        self.facts["job"] = "nightly"
        self.facts["scenario"] = {"slug": "daily", "run": launched["id"]}

    def agent(self):
        """A run requested by an agent and approved, and an app authorized through OAuth."""
        worktree = self.facts["project"]["worktree"]
        pending = self.tool("request_run", worktree=worktree)
        checked(self.admin.post(f"/api/run-approvals/{pending['id']}/decision", json={"approve": True}))
        approved = self.tool("launch_approved_run", worktree=worktree, approval=pending["id"])
        succeeded(lambda: checked(self.admin.get(f"/api/runs/{approved['id']}")))
        self.facts["runs"]["approved"] = approved["id"]
        self.facts["run_approval"] = pending["id"]

        registration = {
            "client_name": "Upgrade agent",
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "none",
        }
        client = checked(self.admin.post("/api/oauth/register", json=registration), 201)["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client,
                "redirect_uri": REDIRECT,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "fixture",
                "resource": MCP,
                "scope": "agent",
            }
        )
        checked(self.member.get("/api/oauth/authorization?" + query))
        decision = checked(
            self.member.post("/api/oauth/authorization", json={"query": query, "approve": True})
        )
        code = parse_qs(urlsplit(decision["redirect"]).query)["code"][0]
        exchange = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": client,
            "redirect_uri": REDIRECT,
            "resource": MCP,
        }
        checked(self.member.post("/api/oauth/token", data=exchange))
        self.facts["oauth_app"] = registration["client_name"]

    def settings(self):
        """Instance settings holding secrets, a shared connection, an SSH key and a conversation."""
        admin, project = self.admin, self.facts["project"]
        connection = {
            "id": "warehouse",
            "name": "Warehouse",
            "connector": "postgres",
            "environments": {"dev": {"host": "db.example.invalid", "password": CONNECTION_PASSWORD}},
        }
        checked(admin.put("/api/catalog/connection?create=true", json=connection))
        checked(admin.put(f"/api/projects/{project['id']}/connections", json={"connections": ["warehouse"]}))
        notifications = {
            "smtp": {
                "host": "smtp.example.invalid",
                "username": "duckpad",
                "password": "upgrade-smtp-password",
                "sender": "duckpad@example.invalid",
            },
            "destinations": [
                {"name": "Data team", "kind": "email", "recipients": ["data@example.invalid"]},
                {"name": "Chat", "kind": "webhook", "url": "https://hooks.example.invalid/duckpad"},
            ],
        }
        checked(admin.put("/api/notification-settings", json=notifications))
        ssh_key = checked(admin.post("/api/ssh-key"))["public_key"]
        provider = {"id": "primary", "kind": "deepseek", "api_key": ASSISTANT_KEY, "models": ["test"]}
        assistant = {
            "enabled": True,
            "providers": [provider],
            "default_provider": "primary",
            "default_model": "test",
        }
        checked(admin.put("/api/assistant/settings", json=assistant))
        conversation = checked(admin.post("/api/assistant/conversations"))["id"]
        context = {
            "page": "pipelines",
            "tab": "flow",
            "project": project["id"],
            "worktree": project["worktree"],
            "branch": "main",
            "environment": "dev",
        }
        turn = {
            "message": "What does this flow compute?",
            "provider": "primary",
            "model": "test",
            "context": context,
        }
        events = admin.post(f"/api/assistant/conversations/{conversation}/messages", json=turn).text
        last = json.loads(events.splitlines()[-1])
        if last.get("turn", {}).get("status") != "complete":
            raise SystemExit(f"Assistant turn failed: {events}")
        self.facts["connection"] = {"id": "warehouse", "password": CONNECTION_PASSWORD}
        self.facts["ssh_public_key"] = ssh_key
        self.facts["assistant"] = {"conversation": conversation, "api_key": ASSISTANT_KEY}


def populate(home):
    from fastapi.testclient import TestClient
    from pydantic_ai.models.function import FunctionModel

    from duckpad.app import create_app
    from duckpad.sealing import KEY_FILE_HEADER

    key = base64.b64encode(hashlib.sha256(b"duckpad upgrade fixture").digest()).decode()
    (home / "duckpad-master.key").write_text(KEY_FILE_HEADER + key + "\n")
    (home / "duckpad-master.key").chmod(0o600)
    app = create_app(home, watch=False, schedule=False)
    # The conversation is real; only the model answering it is local.
    app.state.assistant.configuration.model_override = FunctionModel(stream_function=assistant_reply)
    try:
        with TestClient(app, base_url=BASE) as admin, TestClient(app, base_url=BASE) as member:
            recorder = Recorder(app, admin, member)
            recorder.accounts()
            recorder.project()
            recorder.automation()
            recorder.agent()
            recorder.settings()
    finally:
        app.state.services.close()
    return recorder.facts


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "destination", type=Path, help="New fixture folder, such as tests/fixtures/instances/1.0.0"
    )
    args = parser.parse_args()
    import duckpad

    print(f"Duckpad {duckpad.__version__} from {duckpad.__file__}", flush=True)
    destination = args.destination.resolve()
    destination.mkdir(parents=True)
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    for variable in ("DUCKPAD_MASTER_KEY", "DUCKPAD_MASTER_KEY_FILE"):
        os.environ.pop(variable, None)
    with tempfile.TemporaryDirectory(prefix="duckpad-fixture-") as directory:
        home = Path(directory) / "duckpad"
        home.mkdir(mode=0o700)
        facts = populate(home)
        # The release's own command: its archive is part of what the fixture records.
        command = [
            sys.executable,
            "-m",
            "duckpad",
            "backup",
            str(destination / "backup.tar.gz"),
            "--home",
            str(home),
        ]
        subprocess.run(command, check=True)
    facts = {"duckpad_version": duckpad.__version__, **facts}
    (destination / "instance.json").write_text(json.dumps(facts, indent=2) + "\n")
    print(f"Recorded the fixture of Duckpad {duckpad.__version__} in {destination}")


if __name__ == "__main__":
    main()
