"""Agents' run requests and the decisions of the people who review them.

An agent asks for a run, a signed-in editor of the branch approves or declines it in the
application, and the agent launches an approved request once. Requests are stored, so they
survive a restart and remain as evidence of who approved what.
"""

import time

from .assistant.runs import proposal, run_summary
from .util import Problem, uid

LIFETIME = 15 * 60
# How long answered requests stay readable after they expire.
RETENTION = 30 * 24 * 60 * 60
PENDING_PER_ACCOUNT = 20
REVIEW_PATH = "/run-approvals/"
MOVED = "The branch changed after this request. Request and review a new run."
NOT_FOUND = "Run request not found or expired"


class RunApprovals:
    def __init__(self, services, auth):
        self.services, self.store, self.auth = services, services.store, auth
        self.access = services.engine.access

    # Agents: every call is made with the API token or app authorization that owns the request.

    def request(self, deps, node=""):
        user, _ = deps.check(write=True)
        worktree = deps.context["worktree"]
        # Files saved on disk but not committed yet are committed first, as a launch would: the
        # reviewed commit and the plan's signature then describe the same definitions.
        with self.services.projects.locked(worktree):
            snapshot = self.services.projects.flush(worktree)
            plan = proposal(deps, deps.context["environment"], node, snapshot)
        _, token_name = self.auth.check_api_token(deps.token)
        now = time.time()
        record = {
            "id": uid("approval_"),
            "worktree": worktree,
            "branch": deps.context["branch"],
            "commit": snapshot["commit"],
            "requester": user["id"],
            # The token, or for apps their authorization, whose access tokens are renewed hourly.
            "owner": self.auth.credential(deps.token),
            "token_name": token_name,
            "plan": plan,
            "created": now,
            "expires": now + LIFETIME,
            "decision": None,
            "reviewer": None,
            "decided": None,
            "consumed": False,
            "run": None,
        }
        with self.store.transaction():
            self.store.purge_run_approvals(now, now - RETENTION)
            if len(self.store.waiting_run_approvals(now, user["id"])) >= PENDING_PER_ACCOUNT:
                raise Problem(
                    "Too many run requests await a decision. Wait for answers or for their expiry.", 429
                )
            self.store.put("run_approval", record["id"], record)
        return self.receipt(record)

    def receipt(self, record):
        run = record["run"] and self.store.get("run", record["run"])
        return {
            **{
                k: record[k]
                for k in ("id", "worktree", "branch", "commit", "plan", "expires", "decision", "consumed")
            },
            "review_path": REVIEW_PATH + record["id"],
            "run": run_summary(run) if run else None,
        }

    def current(self, identity):
        """A request an agent can still use: its owner reads and launches it until it expires."""
        record = self.store.get("run_approval", identity)
        if not record or record["expires"] <= time.time():
            raise Problem("Approval not found or expired. Request a new run.", 404)
        return record

    def owned(self, deps, identity):
        user, _ = deps.check()
        record = self.current(identity)
        if record["owner"] != self.auth.credential(deps.token):
            raise Problem("Approval not found", 404)
        self.access.worktree(user, record["worktree"])
        return record

    def launch(self, deps, identity):
        services = self.services
        record = self.owned(deps, identity)
        if (record["worktree"], record["branch"]) != (
            deps.context.get("worktree"),
            deps.context.get("branch"),
        ):
            raise Problem("Use the worktree of the approved request", 409)
        # The repository lock also serializes the decision and the launches of a request.
        with services.projects.locked(record["worktree"]):
            user, _ = deps.check(write=True)
            record = self.current(identity)
            if record["decision"] is not True:
                raise Problem("Explicit human run approval is required", 403)
            if record["run"]:
                return self.receipt(record)["run"]
            if record["consumed"]:
                raise Problem("This approval was consumed. Request a new run.", 409)
            reviewer = self.store.get("user", record["reviewer"]) if record["reviewer"] else None
            if not reviewer or not reviewer["active"] or reviewer.get("service"):
                raise Problem("The approving account is no longer active", 403)
            self.access.worktree(self.auth.public(reviewer), record["worktree"], "editor")
            # Mark used before admission: a failed or lost request must not replay an approval.
            record["consumed"] = True
            self.store.put("run_approval", identity, record)

            def unchanged():
                deps.check(write=True)
                # The run executes what is captured here, under the repository lock: a save made
                # once the lock is released never reaches it.
                captured = services.projects.flush(record["worktree"])
                # Also a change undone since: the human reviewed the requested commit.
                if captured["commit"] != record["commit"]:
                    raise Problem(MOVED, 409)
                current = proposal(deps, record["plan"]["environment"], record["plan"]["node"], captured)
                if current["signature"] != record["plan"]["signature"]:
                    raise Problem("Run configuration changed. Request and review a new run.", 409)
                return captured

            try:
                result = services.engine.launch(
                    record["worktree"],
                    record["plan"]["environment"],
                    record["plan"]["node"] or None,
                    "assistant",
                    requester={
                        "id": user["id"],
                        "username": user["username"],
                        "token_name": record["token_name"],
                        "service": user.get("auth_method") == "service",
                    },
                    approval={
                        "id": identity,
                        "reviewer": {"id": reviewer["id"], "username": reviewer["username"]},
                    },
                    guard=unchanged,
                )
            except Problem as error:
                if error.status == 409 and isinstance(error.detail, dict) and "run" in error.detail:
                    # Another execution holds the worktree and nothing started: retry later.
                    record["consumed"] = False
                    self.store.put("run_approval", identity, record)
                raise
            record["run"] = result["id"]
            self.store.put("run_approval", identity, record)
            return run_summary(result)

    # People: signed-in editors of the branch, never a token.

    def reviewable(self, identity):
        """A request a person can open: answered ones stay readable after their expiry."""
        record = self.store.get("run_approval", identity)
        if not record or (record["decision"] is None and record["expires"] <= time.time()):
            raise Problem(NOT_FOUND, 404)
        return record

    def moved(self, record):
        projects = self.services.projects
        head = projects.git(projects.get(record["worktree"])["path"], "rev-parse", "HEAD")
        return head != record["commit"]

    def account(self, identity):
        user = self.store.get("user", identity) if identity else None
        return (
            {"id": user["id"], "username": user["username"], "service": bool(user.get("service"))}
            if user
            else None
        )

    def status(self, record):
        if record["decision"] is None:
            return "pending"
        if not record["decision"]:
            return "declined"
        if record["run"]:
            return "launched"
        if record["consumed"]:
            return "used"
        return "expired" if record["expires"] <= time.time() else "approved"

    def review(self, identity):
        record = self.reviewable(identity)
        status = self.status(record)
        return {
            **{
                k: record[k]
                for k in ("id", "worktree", "branch", "commit", "created", "expires", "decided", "run")
            },
            "plan": {k: v for k, v in record["plan"].items() if k not in ("signature", "decision")},
            "status": status,
            "requester": {**self.account(record["requester"]), "token_name": record["token_name"]},
            "reviewer": self.account(record["reviewer"]),
            # What the reviewer inspects must still be what the agent requested.
            "moved": status == "pending" and self.moved(record),
        }

    def decide(self, user, identity, approve):
        with self.services.projects.locked(self.reviewable(identity)["worktree"]):
            record = self.reviewable(identity)
            self.access.worktree(user, record["worktree"], "editor")
            if record["decision"] is not None:
                raise Problem("This request has already been answered", 409)
            if approve and self.moved(record):
                raise Problem(MOVED, 409)
            record.update(decision=approve, reviewer=user["id"], decided=time.time())
            self.store.put("run_approval", identity, record)
        return self.review(identity)

    def waiting(self, user):
        """The requests that await a decision this account can make, oldest first."""
        result = []
        for record in self.store.waiting_run_approvals(time.time()):
            try:
                self.access.worktree(user, record["worktree"], "editor")
            except Problem:
                continue
            result.append(
                {
                    **{k: record[k] for k in ("id", "worktree", "branch", "expires")},
                    "environment": record["plan"]["environment"],
                    "requester": {
                        **self.account(record["requester"]),
                        "token_name": record["token_name"],
                    },
                }
            )
        return result
