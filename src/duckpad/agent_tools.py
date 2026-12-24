"""External-agent tools over the assistant's bounded views and application services.

The tools come from the assistant's registry: a tool is published when its `mcp` option says how
external agents call it. The workflow tools below (branches, validation, run requests) are
registered there too, for external agents only.
"""

import inspect
import json
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, get_type_hints

from pydantic import ConfigDict, create_model

from . import secret_references
from .assistant import catalog, editing, knowledge, runs, tools, workspace  # noqa: F401  (registers their tools)
from .assistant.actions import describe
from .assistant.registry import TOOLS as REGISTRY
from .assistant.registry import tool
from .assistant.tools import Dependencies
from .builtin_templates import BUILTINS
from .catalog import secret_names
from .git.workspace import diagnose, require_valid
from .util import Problem, jsonable

MAX_RESPONSE = 128 * 1024


class Policy:
    """External clients use API permissions, independently of a configured LLM provider."""

    def get(self):
        return {"enabled": True, "revision": "mcp", "allow_data": True, "max_rows": 50}

    def secrets(self):
        return []


class TokenAuth:
    def __init__(self, auth):
        self.auth = auth

    def check(self, token):
        return self.auth.check_api_token(token)[0]


@dataclass
class AgentDependencies(Dependencies):
    # Run requests: external agents never launch a run that a person has not approved.
    approvals: Any = None

    def safe(self, value):
        return redact(value, self.secrets or [])


def secrets(ctx, token):
    """Include retained, default and server-referenced connection secrets in output redaction."""
    values = [token, *ctx.assistant.configuration.secrets()]
    for connection in ctx.services.store.all("connection"):
        definition = ctx.services.catalog.connector(connection["connector"]) or {}
        hidden = set(connection.get("secret_fields", [])) | secret_names(definition)
        defaults = {p["name"]: p["default"] for p in definition.get("parameters", []) if "default" in p}
        for environment in connection["environments"].values():
            for name, value in {**defaults, **environment}.items():
                if name not in hidden:
                    continue
                if secret_references.is_reference(value):
                    try:
                        value = secret_references.resolve(value)
                    except Problem:
                        continue
                if value is not None and str(value):
                    text = str(value)
                    values.append(text)
    # Also the forms a secret takes inside a SQL literal or a JSON file of the project.
    values = [
        form
        for text in values
        for form in (
            text,
            text.replace("'", "''"),
            json.dumps(text, ensure_ascii=False)[1:-1],
            json.dumps(text, ensure_ascii=True)[1:-1],
        )
    ]
    return sorted(set(values), key=len, reverse=True)


def redact(value, hidden):
    def mask(value):
        if isinstance(value, str):
            for secret in hidden:
                if secret:
                    value = value.replace(secret, "[redacted]")
            return value
        if isinstance(value, dict):
            return {mask(key): mask(item) for key, item in value.items()}
        if isinstance(value, list):
            return [mask(item) for item in value]
        return "[redacted]" if str(value) in hidden else value

    # Row values arrive as clients read them; definitions keep the integers their files hold.
    return mask(jsonable(value))


def dependencies(ctx, token, worktree="", environment="", hidden=None):
    user, _ = ctx.auth.check_api_token(token)
    context = {"environment": environment or ctx.services.catalog.environment_names()[0]}
    if worktree:
        ctx.access.worktree(user, worktree)
        branch = ctx.services.projects.get(worktree)
        context.update(worktree=worktree, project=branch["project"], branch=branch["branch"])
    return AgentDependencies(
        ctx.services,
        TokenAuth(ctx.auth),
        token,
        Policy(),
        "mcp",
        context,
        secrets=hidden if hidden is not None else secrets(ctx, token),
        approvals=ctx.run_approvals,
    )


@tool(mcp="read", assistant=False)
def validate_project(ctx):
    """Validate current working definitions without executing code. Return revision and Git commit."""
    branch = tools.reading(ctx)
    snapshot = ctx.deps.services.projects.snapshot(branch.worktree)
    _, errors = diagnose(snapshot["files"])
    return {
        "valid": not errors,
        "errors": errors,
        "revision": snapshot["revision"],
        "commit": snapshot["commit"],
    }


@tool(mcp="write", assistant=False)
def create_branch(ctx, name: str):
    """Create a working branch from worktree. Return its worktree ID; never merge a branch."""
    ctx.deps.check(write=True)
    branch = ctx.deps.services.projects.branch(ctx.deps.context["worktree"], name)
    return {k: branch[k] for k in ("id", "project", "branch")}


@tool(mcp="read", assistant=False)
def list_templates(ctx, template: str = "", offset: int = 0, limit: int = 20):
    """List the release's built-in templates, or read one's SQL. read_flow lists a project's templates."""
    ctx.deps.check()
    if template:
        if template not in BUILTINS:
            raise Problem("Template not found", 404)
        return {"id": template, "sql": BUILTINS[template]}
    return tools.page([{"id": name} for name in BUILTINS], offset, limit)


@tool(mcp="write", assistant=False)
def request_run(ctx, node: str = ""):
    """Request human approval for a run or node preview; returns a review path. Does not execute."""
    return ctx.deps.approvals.request(ctx.deps, node)


@tool(mcp="read", assistant=False)
def read_approval(ctx, approval: str):
    """Read a run request made by this token, including its human decision and expiry."""
    approvals = ctx.deps.approvals
    return approvals.receipt(approvals.owned(ctx.deps, approval))


@tool(mcp="write", assistant=False)
def launch_approved_run(ctx, approval: str):
    """Consume a human-approved request and launch it once; repeat calls return the same run."""
    return ctx.deps.approvals.launch(ctx.deps, approval)


# Definition reads that page or truncate text: they read masked files and bundle.
MASKED_READS = (
    tools.read_flow,
    tools.read_file,
    tools.read_sql,
    tools.read_documentation,
    tools.read_variables,
    tools.search_project,
)


class Tool:
    def __init__(self, function, *, write=False, edit=False, branch=True):
        # `branch`: whether the call names the branch and environment it works on.
        self.function, self.write, self.edit, self.branch = function, write, edit, branch
        fields: dict[str, Any] = {}
        hints = get_type_hints(function, include_extras=True)
        for name, param in inspect.signature(function).parameters.items():
            if name in ("ctx", "worktree", "environment"):
                continue
            fields[name] = (hints[name], ... if param.default is inspect.Parameter.empty else param.default)
        if branch:
            fields["worktree"] = (str, ... if write else "")
            fields["environment"] = (str, "")
        if edit:
            fields["revision"] = (str, ...)
        self.arguments = create_model(
            function.__name__ + "Arguments", __config__=ConfigDict(extra="forbid"), **fields
        )
        # Built once: a stateless MCP request lists the tools again before every call.
        self.definition = {
            "name": function.__name__,
            "description": inspect.getdoc(function) or "",
            "inputSchema": self.arguments.model_json_schema(),
            "annotations": {"readOnlyHint": not write, "openWorldHint": write},
        }

    def public(self):
        return deepcopy(self.definition)

    def call(self, ctx, token, raw, hidden):
        args = self.arguments.model_validate(raw)
        # Keep nested operation models: edit_flow uses their discriminated Python types.
        values = {name: getattr(args, name) for name in type(args).model_fields}
        deps = dependencies(ctx, token, values.pop("worktree", ""), values.pop("environment", ""), hidden)
        deps.check(write=self.write)
        if self.function in MASKED_READS:
            # Mask complete definitions before pagination and truncation; otherwise an offset or a
            # cut long string could split a credential and reveal it in pieces.
            branch = deps.branch()
            snapshot = branch.snapshot()
            snapshot["files"] = deps.safe(snapshot["files"])
            snapshot["bundle"] = deps.safe(snapshot["bundle"])
            deps.snapshots[branch.worktree] = snapshot
        revision = values.pop("revision", None)
        if self.edit:
            projects = deps.services.projects

            def writer(call, before, files, details):
                # `uv lock` can take long and use the network: resolve before taking any lock.
                files = projects.lock_dependencies(deps.context["worktree"], files)
                with projects.locked(deps.context["worktree"]):
                    deps.check(write=True)
                    current = projects.snapshot(deps.context["worktree"])
                    if current["revision"] != revision or before["revision"] != revision:
                        raise Problem(
                            "Branch changed. Validate and read its latest revision before editing.", 409
                        )
                    if current["conflicts"]:
                        raise Problem("Resolve the pending project conflict before editing", 409)
                    require_valid(files, "The proposed changes are invalid", baseline=current["files"])
                    result = projects.write(
                        deps.context["worktree"],
                        revision,
                        files,
                        validate=True,
                        message="feat(project): apply external agent edit",
                        relock=False,
                    )
                return {
                    "revision": result["revision"],
                    "commit": result["commit"],
                    **describe(current["files"], result["files"]),
                    **details,
                }

            deps.writer = writer
        result = self.function(SimpleNamespace(deps=deps, tool_call_id="mcp"), **values)
        deps.check(write=self.write)
        return result


# The assistant modules imported above have registered their tools. Sorted by name, the listing
# does not depend on the order in which the server imported them.
TOOLS = {
    name: Tool(
        spec.function,
        write=spec.mcp in ("write", "edit"),
        edit=spec.mcp == "edit",
        branch=spec.mcp != "catalog",
    )
    for name, spec in sorted(REGISTRY.items())
    if spec.mcp
}
# The tools of a Catalog only token.
CATALOG_TOOLS = {name: tool for name, tool in TOOLS.items() if REGISTRY[name].mcp == "catalog"}
