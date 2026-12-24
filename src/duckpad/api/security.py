"""Request admission and explicit resource authorization dependencies."""

import re
from collections.abc import Callable
from urllib.parse import urlparse

from fastapi import Request

from .. import oauth
from ..auth import BEARER_PREFIXES, OAUTH_TOKEN_PREFIX, Auth
from ..oidc import CALLBACK_PATH
from ..types import Record
from ..util import Problem
from .http import session_token

PUBLIC_API_PATHS = {
    "/api/login",
    "/api/setup",
    "/api/oidc/provider",
    "/api/oidc/login",
    CALLBACK_PATH,
    # Apps authenticate to these OAuth endpoints with their own credentials, never with cookies.
    oauth.REGISTER_PATH,
    oauth.TOKEN_PATH,
    oauth.REVOKE_PATH,
}
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
WORKTREE_RESOURCE = re.compile(r"/api/worktrees/(?P<worktree>[^/]+)(?:/.*)?")


def protected_path(path: str) -> bool:
    return path.startswith("/api/") and path not in PUBLIC_API_PATHS


def protected(request: Request) -> bool:
    return protected_path(request.url.path)


def admit(request: Request, auth: Auth) -> dict[str, str] | None:
    """Authenticate in the threadpool; leave resource checks to route dependencies."""
    user = None
    if protected(request):
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
        request.state.token_name = None
        if scheme.lower() == "bearer" and bearer.startswith(BEARER_PREFIXES):
            # Apps' tokens, and API tokens created for agents, only open the agent API, which
            # decides the tools they may call.
            agent = request.url.path.startswith(oauth.AGENT_PREFIX)
            audience = None
            if agent and bearer.startswith(OAUTH_TOKEN_PREFIX):
                # An app's token also belongs to the origin it was issued for.
                base = oauth.origin(request)
                if base is None:
                    raise Problem("Authentication required", 401)
                audience = oauth.resource(base)
            user, request.state.token_name = auth.check_api_token(bearer, audience, agent=agent)
        else:
            user = auth.check(session_token(request))
        request.state.user = user
    if request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            raise Problem("Cross-origin writes are not allowed", 403)
    return auth.commit_identity(user) if user else None


def signed_in(request: Request) -> Record:
    return request.state.user


def instance_admin(request: Request) -> None:
    request.app.state.access.instance_admin(signed_in(request))


def project_role(role: str) -> Callable:
    def authorize(project: str, request: Request) -> None:
        request.app.state.access.require(signed_in(request), project, role)

    return authorize


def worktree_role(role: str) -> Callable:
    def authorize(worktree: str, request: Request) -> None:
        request.app.state.access.worktree(signed_in(request), worktree, role)

    return authorize


def job_role(role: str) -> Callable:
    def authorize(slug: str, request: Request) -> None:
        job = request.app.state.jobs.get(slug)
        request.app.state.access.require(signed_in(request), job["project"], role)

    return authorize


def scenario_role(role: str) -> Callable:
    def authorize(scenario: str, request: Request) -> None:
        record = request.app.state.scenarios.get(scenario)
        request.app.state.access.require(signed_in(request), record["project"], role)

    return authorize


def scenario_run_role(role: str) -> Callable:
    def authorize(scenario_run: str, request: Request) -> None:
        record = request.app.state.services.store.get("scenario_run", scenario_run)
        scenario = record and request.app.state.services.store.get("scenario", record["scenario"])
        if not scenario:
            raise Problem("Resource not found", 404)
        request.app.state.access.require(signed_in(request), scenario["project"], role)

    return authorize


def run_role(role: str) -> Callable:
    def authorize(run: str, request: Request) -> None:
        record = request.app.state.services.store.get("run", run)
        if not record:
            raise Problem("Resource not found", 404)
        access = request.app.state.access
        if record.get("trigger") == "job":
            access.require(signed_in(request), record["project"], role)
        else:
            access.worktree(
                signed_in(request), record["worktree"], "reader" if role == "reader" else "editor"
            )

    return authorize


def run_approval_reviewer(approval: str, request: Request) -> None:
    """Editors of the branch review the runs that agents request on it."""
    record = request.app.state.run_approvals.reviewable(approval)
    request.app.state.access.worktree(signed_in(request), record["worktree"], "editor")


def conflict_role(conflict: str, request: Request) -> None:
    record = request.app.state.services.store.get("conflict", conflict)
    if not record:
        raise Problem("Resource not found", 404)
    request.app.state.access.worktree(signed_in(request), record["worktree"], "editor")


def no_api_token(message: str) -> Callable:
    def authorize(request: Request) -> None:
        if request.state.token_name is not None:
            raise Problem(message, 403)

    return authorize


def authorize_unknown_route(request: Request) -> None:
    """Preserve worktree visibility and write restrictions for missing routes or methods.

    Registered endpoints declare their own permissions. The SPA fallback and framework
    405 handler still hide unavailable worktrees before reporting an unsupported URL.
    """
    if match := WORKTREE_RESOURCE.fullmatch(request.url.path):
        request.app.state.access.worktree(
            signed_in(request), match["worktree"], "reader" if request.method == "GET" else "editor"
        )
