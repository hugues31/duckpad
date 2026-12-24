"""The agent API: bearer-authenticated tools over HTTP and MCP, a few calls at a time per token."""

import asyncio
import contextvars
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from starlette.routing import Route

from . import agent_tools, mcp_server, oauth
from .api.http import problem_response
from .auth import BEARER_PREFIXES, CATALOG_ONLY, OAUTH_TOKEN_PREFIX
from .uploads import limited_body
from .util import Problem

PREFIX = "/api/agent"
MAX_REQUEST = 256 * 1024
CALLS_PER_TOKEN = 4
AGENT_THREADS = 16


def bearer(request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.startswith(BEARER_PREFIXES):
        raise Problem("An API token or an app authorization is required for external agent tools", 401)
    return token


def review_base(request, token):
    """The origin for full review links: only apps' tokens, which are bound to the origin they use.

    An API token works on any address that reaches the instance, so its Host header could name
    another site; review links then stay relative.
    """
    return oauth.origin(request) if token.startswith(OAUTH_TOKEN_PREFIX) else None


def failure(error):
    return {
        "ok": False,
        "error": {
            "code": {
                401: "unauthenticated",
                403: "forbidden",
                404: "not_found",
                409: "conflict",
                413: "response_too_large",
                422: "invalid_request",
                429: "too_many_requests",
            }.get(error.status, "request_failed"),
            "status": error.status,
            "message": str(error),
            "details": error.detail,
        },
    }


class AgentAPI:
    def __init__(self, context):
        self.context = context
        # Guards the call counts only; never held during project work.
        self.lock = threading.Lock()
        self.calls = Counter()
        # Calls can wait (wait_for_run, repository locks): their own threads leave the shared
        # pool to the application's routes.
        self.executor = ThreadPoolExecutor(AGENT_THREADS, thread_name_prefix="duckpad-agent")
        self.tools = agent_tools.TOOLS

    async def dispatch(self, token, name, arguments, base=None):
        """Run a tool call on the agent threads, a few at a time per token or app authorization.

        With `base`, run requests also return the full `review_url` to give to a person.
        """
        try:
            key = self.context.auth.credential(token)
        except Problem as error:
            return failure(error)
        with self.lock:
            if self.calls[key] >= CALLS_PER_TOKEN:
                return failure(Problem("Too many concurrent tool calls. Wait for one to finish.", 429))
            self.calls[key] += 1
        try:
            context = contextvars.copy_context()
            result = await asyncio.get_running_loop().run_in_executor(
                self.executor, context.run, self.call, token, name, arguments
            )
            receipt = result.get("result")
            if base and isinstance(receipt, dict) and isinstance(receipt.get("review_path"), str):
                receipt["review_url"] = base + receipt["review_path"]
            return result
        finally:
            with self.lock:
                self.calls[key] -= 1
                if not self.calls[key]:
                    del self.calls[key]

    def opened(self, token):
        """The tools a token opens: all of them, or those that read published datasets."""
        return agent_tools.CATALOG_TOOLS if self.context.auth.catalog_only(token) else self.tools

    def require_opened(self, token, name):
        if self.context.auth.catalog_only(token) and name not in agent_tools.CATALOG_TOOLS:
            raise Problem(CATALOG_ONLY, 403)

    def listing(self, token):
        self.context.auth.check_api_token(token)
        return [tool.public() for tool in self.opened(token).values()]

    async def mcp(self, scope, receive, send):
        """Streamable HTTP MCP for API tokens and apps: the tools of /tools, without a client bridge."""
        request = Request(scope, receive)
        if request.method != "POST":
            # Stateless: no session to resume or delete, and no stream of server messages.
            response = problem_response(
                Problem("This MCP endpoint only accepts POST", 405), {"Allow": "POST"}
            )
            await response(scope, receive, send)
            return
        await limited_body(MAX_REQUEST, "request")(request)
        token = bearer(request)
        base = review_base(request, token)

        async def listing():
            return await run_in_threadpool(self.listing, token)

        async def call(name, arguments):
            return await self.dispatch(token, name, arguments, base)

        catalog_only = await run_in_threadpool(self.context.auth.catalog_only, token)
        instructions = mcp_server.CATALOG_INSTRUCTIONS if catalog_only else mcp_server.INSTRUCTIONS
        await mcp_server.serve_http(mcp_server.server(listing, call, instructions), scope, receive, send)

    def call(self, token, name, arguments):
        hidden = agent_tools.secrets(self.context, token)
        try:
            self.require_opened(token, name)
            if name not in self.tools:
                raise Problem("Unknown agent tool", 404)
            result = self.tools[name].call(self.context, token, arguments, hidden)
            result = agent_tools.redact({"ok": True, "result": result}, hidden)
            if len(json.dumps(result).encode()) > agent_tools.MAX_RESPONSE:
                raise Problem("Response too large. Request fewer rows or a smaller section.", 413)
            return result
        except ValidationError as error:
            detail = [{"location": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in error.errors()]
            result = failure(Problem("Invalid tool arguments", 422, detail))
        except Problem as error:
            result = failure(error)
        result = agent_tools.redact(result, hidden)
        if len(json.dumps(result).encode()) > agent_tools.MAX_RESPONSE:
            return failure(Problem("Error details exceed the response limit. Make a smaller change.", 413))
        return result

    def router(self):
        api = APIRouter(prefix=PREFIX)

        @api.get("/tools")
        def listing(request: Request):
            return self.listing(bearer(request))

        @api.post("/tools/{name}")
        async def call(name: str, request: Request):
            await limited_body(MAX_REQUEST, "request")(request)
            token = bearer(request)
            # Refused by the token itself, like any other route: HTTP 403, not a tool's answer.
            await run_in_threadpool(self.require_opened, token, name)
            try:
                data = await request.json()
            except ValueError:
                raise Problem("Send a JSON object of tool arguments", 422) from None
            return await self.dispatch(token, name, data, review_base(request, token))

        api.routes.append(Route(PREFIX + "/mcp", ASGIEndpoint(self.mcp), include_in_schema=False))
        return api


class ASGIEndpoint:
    """Mounts a handler as a raw ASGI app: Starlette wraps functions and methods as request handlers."""

    def __init__(self, handle):
        self.handle = handle

    async def __call__(self, scope, receive, send):
        await self.handle(scope, receive, send)
