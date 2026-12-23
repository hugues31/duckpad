"""Application wiring, lifecycle and static interface."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, automation
from .agent_api import AgentAPI
from .api import (
    account,
    admin,
    approvals,
    data_catalog,
    git,
    http,
    jobs,
    oauth,
    projects,
    published_datasets,
    results,
    scenarios,
    session,
    worktrees,
)
from .api.context import Context
from .api.security import authorize_unknown_route
from .assistant.api import router as assistant_router
from .assistant.service import Assistant
from .auth import Auth
from .jobs import Jobs
from .monitoring import Monitoring
from .notifications import Notifications
from .oauth import OAuth
from .oidc import OIDC
from .python_environment import setup_timeout
from .run_approvals import RunApprovals
from .scenarios import Scenarios
from .services import Services
from .util import SECURE_COOKIES, Problem, environment_flag

STATIC = Path(__file__).parent / "static"


def create_app(
    home: Path, watch: bool = True, *, trusted_local: bool = False, schedule: bool = True
) -> FastAPI:
    """`schedule` starts the scenario scheduler with the application."""
    environment_flag(SECURE_COOKIES)  # An unknown value stops the start instead of disabling it.
    setup_timeout()  # So does an invalid limit for dependency setup.
    services = Services.open(home, isolated=not trusted_local)
    auth = Auth(services.store)
    jobs_service, notifications = Jobs(services), Notifications(services.store)
    ctx = Context(
        services=services,
        auth=auth,
        oidc=OIDC(services.store, auth),
        oauth=OAuth(services.store, auth),
        run_approvals=RunApprovals(services, auth),
        jobs=jobs_service,
        scenarios=Scenarios(services, jobs_service, notifications),
        notifications=notifications,
        monitoring=Monitoring(services.store.paths.home),
        assistant=Assistant(services, auth),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        with ctx.monitoring.logs.capture():
            try:
                services.projects.remove_builtin_copies()
                if watch:
                    services.projects.start_watcher()
                if schedule:
                    ctx.scenarios.start()
                yield
            finally:
                ctx.scenarios.close()
                services.close()

    app = FastAPI(
        title="Duckpad",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.services = services
    app.state.auth = auth
    app.state.oidc = ctx.oidc
    app.state.oauth = ctx.oauth
    app.state.access = ctx.access
    app.state.assistant = ctx.assistant
    app.state.jobs = ctx.jobs
    app.state.scenarios = ctx.scenarios
    app.state.run_approvals = ctx.run_approvals
    app.state.agent_api = AgentAPI(ctx)
    http.install(app, auth)
    app.include_router(app.state.agent_api.router())
    app.include_router(assistant_router(ctx.assistant))
    app.include_router(automation.router(ctx.jobs, ctx.scenarios, ctx.access))
    for module in (
        session,
        account,
        admin,
        data_catalog,
        published_datasets,
        oauth,
        approvals,
        projects,
        worktrees,
        git,
        jobs,
        scenarios,
        results,
    ):
        # Keep the internal route inventory flat for access audits and application tooling.
        app.router.routes.extend(module.router(ctx).routes)

    # Interface

    if (STATIC / "site" / "index.html").exists():
        app.mount("/site", StaticFiles(directory=STATIC / "site", html=True), name="website")

    if (STATIC / "assets").exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}", response_model=None)
    def frontend(path: str, request: Request) -> Response:
        if path == "api" or path.startswith("api/"):
            authorize_unknown_route(request)
            raise Problem("Not found", 404)
        if path.startswith(".well-known/"):
            # Discovery clients probe several documents; only those Duckpad serves answer 200.
            raise Problem("Not found", 404)
        if (STATIC / "index.html").exists():
            return FileResponse(STATIC / "index.html")
        return JSONResponse(
            {"message": "Build the frontend: cd frontend && npm install && npm run build"}, status_code=503
        )

    return app
