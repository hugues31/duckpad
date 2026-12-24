"""Small read-only views over the same services and authorization as the HTTP API.

A conversation is not tied to a page: each turn carries the page context it was sent from. A
turn's `Dependencies` hold who asks, from which page and under which instance policy; a `Branch`
is one working branch a tool call reads with that user's rights: the open one, or another the
user can open.
"""

import dataclasses
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import RunContext

from .. import builtin_templates, variables
from ..column_documentation import column_types, described_columns, described_datasets, resolve_sources
from ..components import expand_for
from ..execution.aggregates import Measure
from ..execution.samples import Sample
from ..graph import connection_references, reachable
from ..node_code import code_path, find_node, template_path
from ..node_names import node_name
from ..project_schema import documentation
from ..search import node_entries
from ..services import Services
from ..util import Problem, jsonable
from .registry import tool

LOST_ACCESS = "This conversation read content you can no longer open. Start a new conversation."

# One camelCase or kebab-case word, as frontend areas and route slugs are. The model reads these
# names as validated context, so they stay short and free of spaces and punctuation.
NAVIGATION_NAME = r"[a-z][A-Za-z0-9-]{0,39}"
# Every tool result stays within a few thousand tokens, whatever the width of an output: the
# items of a page fit in this many characters of JSON, and a long string keeps its first ones.
MAX_RESULT_CHARS = 16000
MAX_TEXT_CHARS = 2000
# Columns a schema or a page of values lists at once, and values a page holds (rows times columns):
# a wide output returns fewer rows, and its next columns through column_offset.
MAX_COLUMNS = 50
MAX_CELLS = 1000


class PageContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Navigation names describe the page; resource identifiers below determine access.
    page: str = Field(pattern=f"^{NAVIGATION_NAME}$")
    tab: str | None = Field(default=None, pattern=f"^{NAVIGATION_NAME}$")
    section: str = Field(default="", pattern=f"^({NAVIGATION_NAME})?$")
    project: str | None = None
    worktree: str = ""
    branch: str = Field(default="", max_length=255)
    node: str = Field(default="", max_length=512)
    file: str = Field(default="", max_length=512)
    environment: str = Field(default="", max_length=100)
    run: str = Field(default="", max_length=100)


class ToolAuth(Protocol):
    def check(self, token: str) -> dict: ...


class ToolPolicy(Protocol):
    def get(self) -> dict: ...

    def secrets(self) -> list[str]: ...


@dataclass
class Dependencies:
    services: Services
    auth: ToolAuth
    token: str
    configuration: ToolPolicy
    revision: str
    context: dict
    writer: Callable | None = None
    launcher: Callable | None = None
    # Credentials of the settings revision; `check` fails once a newer revision is saved.
    secrets: list[str] | None = None
    # Tool calls whose result reports a failure. A successful result can also hold an "error"
    # field, such as the error of an inspected run.
    failed: set[str] = dataclasses.field(default_factory=set)
    # Worktree -> the committed files a branch had when the turn first read it, or last saved it.
    snapshots: dict[str, dict] = dataclasses.field(default_factory=dict)
    # Tool call -> what it read: branches by worktree, and "instance" for connection details.
    # Its chat card keeps these reads for later turns, sent from any page.
    reads: dict[str, dict[str, dict]] = dataclasses.field(default_factory=dict)
    # What the conversation's earlier turns read (see `recorded_reads`).
    earlier: list[dict] = dataclasses.field(default_factory=list)
    # Tool call -> the edit its user confirmed, when this response resumes after a confirmation.
    confirmed: dict[str, dict] = dataclasses.field(default_factory=dict)
    # The last query on published datasets that was computed, with all the rows it returned.
    answer: dict | None = None

    def __post_init__(self):
        if self.secrets is None:
            self.secrets = self.configuration.secrets()

    def check(self, *, data=False, write=False):
        user = self.auth.check(self.token)
        config = self.configuration.get()
        if not config["enabled"] or config["revision"] != self.revision:
            raise Problem("Assistant settings changed. Start a new turn.", 409)
        if data and not config["allow_data"]:
            raise Problem("The assistant cannot read data", 403)
        access = self.services.engine.access
        worktree = self.context.get("worktree")
        if worktree:
            access.worktree(user, worktree, "editor" if write else "reader")
            current = self.services.projects.get(worktree)
            if current["project"] != self.context["project"] or current["branch"] != self.context["branch"]:
                raise Problem("The open branch changed. Try again.", 409)
            if (
                write
                and self.services.projects.git(current["path"], "symbolic-ref", "-q", "HEAD", check=False)
                != "refs/heads/" + self.context["branch"]
            ):
                raise Problem("The open branch changed. Try again.", 409)
        elif self.context.get("project"):
            access.require(user, self.context["project"])
        if write and not worktree:
            raise Problem("Open a project branch to edit its content", 403)
        # What the conversation read goes back to the provider with the next request.
        self.require_reads(user, [*self.earlier, *self.turn_reads()])
        return user, config

    def can_write(self):
        user, _ = self.check()
        access = self.services.engine.access
        worktree = self.context.get("worktree")
        # Job results are read-only for every role; their runs start from the Job.
        return (
            bool(worktree)
            and not self.services.projects.get(worktree).get("read_only")
            and access.role(user, self.context["project"]) in ("editor", "admin")
        )

    def branch(self, worktree="", *, call=""):
        """The branch a tool call reads: the open one by default, or another its user can open.

        Access is rechecked on every call, and the read is recorded for its tool call.
        """
        user, _ = self.check()
        opened = self.context.get("worktree")
        worktree = worktree or opened
        if not worktree:
            raise Problem("No branch is open on this page. Pass a worktree ID from list_projects.", 422)
        if worktree == opened:
            project, name, environment = (self.context[k] for k in ("project", "branch", "environment"))
        else:
            try:
                project = self.services.engine.access.worktree(user, worktree)
            except Problem as error:
                if error.status != 404:
                    raise
                # The same answer for a missing branch and for a project its user cannot open.
                raise Problem("Branch not found. Use a worktree ID from list_projects.", 404) from None
            name, environment = self.services.projects.get(worktree)["branch"], self.environment()
        scope = self.reads.get(call, {}).get(worktree)
        if scope is None and call:
            scope = self.read(
                call,
                worktree,
                project=project,
                worktree=worktree,
                project_name=self.services.store.get("project", project)["name"],
                branch=name,
            )
        return Branch(self, project, worktree, name, environment, scope)

    def read(self, call, key, **scope):
        """Record what a tool call reads: a branch, a published dataset, the tables of a connection,
        or the instance as its administrator.

        The author must keep access to it (`require_reads`), and an edit of a branch whose project
        the conversation has read beyond waits for the user's confirmation (`read_outside`).
        """
        return self.reads.setdefault(call, {}).setdefault(key, scope) if call else None

    def turn_reads(self):
        # Copies: a tool call records its read while the response stream rechecks access.
        return [read for reads in list(self.reads.values()) for read in list(reads.values())]

    def require_reads(self, user, reads):
        """Refuse a conversation whose author can no longer open what it read."""
        engine = self.services.engine
        keys = ("instance", "project", "dataset", "connection")
        reads = {tuple(read.get(key) for key in keys): read for read in reads}.values()
        connections = {read["connection"] for read in reads if read.get("connection")}
        # One catalog search can read them all: list those its author sees once, not for each.
        if connections and not connections <= {
            c["id"] for c in engine.data_catalog.visible_connections(user)
        }:
            raise Problem(LOST_ACCESS, 409)
        try:
            for read in reads:
                if read.get("instance"):
                    engine.access.instance_admin(user)
                # Unpublished since, only the project tells whether its reader could still open it.
                if (dataset := read.get("dataset")) and (
                    self.services.store.get("published_dataset", dataset) or not read.get("project")
                ):
                    engine.published_datasets.get(user, dataset)
                elif read.get("project"):
                    engine.access.require(user, read["project"])
        except Problem:
            raise Problem(LOST_ACCESS, 409) from None

    def read_outside(self):
        """Whether the conversation holds what the members of the open project may not see:
        content of another project, or connection settings read as an instance administrator.

        Text planted in what the conversation read could have that content written into the open
        branch: an edit then waits for the user's confirmation (see `editing.save`).
        """
        store, project = self.services.store, self.context.get("project")

        def outside(read):
            if dataset := read.get("dataset"):
                record = store.get("published_dataset", dataset) or {"access": "members", **read}
                return record["access"] != "everyone" and record.get("project") != project
            if connection := read.get("connection"):
                return connection not in self.services.engine.access.record(project)["connections"]
            return read.get("instance") or read.get("project") != project

        return any(outside(read) for read in [*self.earlier, *self.turn_reads()])

    def environment(self):
        """The page's environment, or the first configured one on a page that selects none."""
        names = self.services.catalog.environment_names()
        selected = self.context.get("environment")
        return selected if selected in names else names[0]

    def recheck_reads(self):
        """Recheck the results earlier turns read, before they go back to a provider; `check`
        rechecks access to what the conversation read on every call.

        Results follow the connection grants of their branch and of their runs. A branch deleted
        or a run that retention removed since is skipped while its project is still open to the
        user: its connections are unknown, and refusing it would block the conversation for good.
        """
        self.check()
        store, access = self.services.store, self.services.engine.access
        runs = set()
        try:
            for read in self.earlier:
                if read.get("results") and store.get("worktree", read["worktree"]):
                    self.branch(read["worktree"]).recheck_connections()
                runs.update(read.get("runs", []))
            for identity in sorted(runs):
                if (record := store.get("run", identity)) is not None:
                    access.connections(record["project"], list(record.get("connections", {})))
        except Problem:
            raise Problem(LOST_ACCESS, 409) from None

    def safe(self, value):
        """Redact configured credentials even if user-authored content happens to repeat one.

        Tool results need no call: `guarded` redacts each of them. Row values arrive as clients
        read them; definitions and recorded actions keep the integers their files hold.
        """
        text = json.dumps(jsonable(value), ensure_ascii=False)
        for key in self.secrets or ():
            if key:
                text = text.replace(json.dumps(key, ensure_ascii=False)[1:-1], "[redacted]")
        return json.loads(text)


@dataclass
class Branch:
    """One working branch, read with the rights its turn's user has when a tool call resolves it."""

    deps: Dependencies
    project: str
    worktree: str
    name: str
    environment: str
    # The read its tool call records.
    scope: dict | None = None

    def snapshot(self):
        """The committed files, the same for the whole turn unless the turn saves the branch."""
        snapshots = self.deps.snapshots
        if self.worktree not in snapshots:
            snapshots[self.worktree] = self.deps.services.projects.snapshot(self.worktree, committed=True)
        return deepcopy(snapshots[self.worktree])

    def require_results(self, *, data=False):
        """Admit a read of the results the branch retains in its environment: their schemas and
        compiled SQL, or with `data` their values."""
        self.deps.check(data=data)
        snapshot = self.snapshot()
        self.deps.services.catalog.environment(self.environment)
        if not snapshot["bundle"]:
            raise Problem("Project files are invalid")
        nodes, _, _ = expand_for(snapshot["bundle"], self.environment, tolerant=False)
        self.require_connections(nodes)
        if self.scope is not None:
            self.scope["results"] = True

    def recheck_connections(self):
        """Recheck the grants of the connections the branch references, before earlier tool
        results go back to a provider.

        A broken project must not block the conversation that helps repair it: the expansion is
        tolerant, and files that form no bundle reference no connection.
        """
        bundle = self.snapshot()["bundle"]
        if bundle:
            self.deps.services.catalog.environment(self.environment)
            self.require_connections(expand_for(bundle, self.environment, tolerant=True)[0])

    def output_columns(self, bundle, node, port):
        """The column names of an expanded output in the branch's environment, from schema metadata only.

        None when the output was never run there or its rows come from a connection that is not
        granted. Errors elsewhere in the flow do not matter.
        """
        services = self.deps.services
        try:
            services.catalog.environment(self.environment)
            nodes, edges, _ = expand_for(bundle, self.environment, tolerant=True)
            lineage = reachable({node}, edges, upstream=True)
            self.require_connections({k: v for k, v in nodes.items() if k in lineage})
        except Problem:
            return None
        context = services.engine.pool.find(self.worktree, self.environment)
        if not context:
            return None
        with context.lock:
            dataset = context.outputs.get(node, {}).get(port)
            return {column["name"] for column in dataset.columns} if dataset else None

    def require_connections(self, nodes):
        # Also recheck old result reads after a grant has been revoked.
        self.require_grants([ref for node in nodes.values() for ref in connection_references(node)])

    def require_grants(self, references):
        """Refuse results that come through a connection the branch's project is not granted.

        On the open branch the refusal ends the turn, as a lost permission does. Elsewhere the
        tool call reports it and the turn continues.
        """
        try:
            self.deps.services.engine.access.connections(self.project, references)
        except Problem:
            if self.worktree == self.deps.context.get("worktree"):
                raise
            raise Problem(
                "This branch uses a connection that is not granted to its project: "
                "its results cannot be read.",
                409,
            ) from None


def reading(ctx, worktree=""):
    """The branch a reading tool call names, or the open one."""
    return ctx.deps.branch(worktree, call=ctx.tool_call_id)


def recorded_reads(turns):
    """What the tool calls of a conversation's turns read, each once."""
    reads = {}
    for turn in turns:
        for card in turn.get("tools", []):
            for read in card.get("reads", []):
                reads[json.dumps(read, sort_keys=True)] = read
    return list(reads.values())


def validate_context(services, user, context: PageContext):
    value = context.model_dump()
    access = services.engine.access
    if context.project:
        access.require(user, context.project)
    if not context.worktree:
        if context.node or context.file or context.branch or context.tab or context.run:
            raise Problem("Page context requires an open working branch", 422)
        # These pages show no result: an environment that no longer exists selects none.
        if context.environment not in services.catalog.environment_names():
            value["environment"] = ""
        if context.project:
            value["project_name"] = services.store.get("project", context.project)["name"]
        return value
    project = access.worktree(user, context.worktree)
    worktree = services.projects.get(context.worktree)
    if context.project != project or context.branch != worktree["branch"]:
        raise Problem("Page context does not match the working branch", 422)
    services.catalog.environment(context.environment)
    if context.run:
        run = services.store.get("run", context.run)
        if not run or any(run[k] != value[k] for k in ("project", "worktree", "branch", "environment")):
            raise Problem("Execution not found", 404)
    snapshot = services.projects.snapshot(context.worktree, committed=True)
    if context.node:
        entries = node_entries(snapshot["bundle"] or {})
        match = next((n for n in entries if "::".join([*n["path"], n["node"]]) == context.node), None)
        if match is None and context.run:
            match = services.store.get("run", context.run)["nodes"].get(context.node)
        if match is None:
            raise Problem("The selected node does not exist", 422)
        value["node_name"] = match["label"]
    if context.file and context.file not in snapshot["files"]:
        raise Problem("The open file does not exist", 422)
    value["project_name"] = services.store.get("project", project)["name"]
    return value


def page(items, offset=0, limit=20):
    offset, limit = max(0, offset), max(1, min(50, limit))
    values = list(items)
    selected = values[offset : offset + limit]

    # Bound nested strings/collections too: flow parameters and diagnostics can be large.
    def compact(value, depth=0):
        if isinstance(value, str):
            if len(value) <= MAX_TEXT_CHARS:
                return value
            return value[:MAX_TEXT_CHARS] + "… [truncated; read the file for more]"
        if depth > 8:
            return "[nested content; read the file for more]"
        if isinstance(value, dict):
            return {k: compact(v, depth + 1) for k, v in list(value.items())[:50]}
        if isinstance(value, list):
            return [compact(v, depth + 1) for v in value[:50]]
        return value

    selected = [compact(v) for v in selected]
    while len(json.dumps(selected, default=str)) > MAX_RESULT_CHARS and len(selected) > 1:
        selected.pop()
    end = offset + len(selected)
    return {"items": selected, "total": len(values), "next_offset": end if end < len(values) else None}


@tool(mcp="read")
def read_flow(
    ctx: RunContext[Dependencies],
    section: Literal["nodes", "edges", "components", "templates"],
    component: str = "",
    offset: int = 0,
    limit: int = 20,
    worktree: str = "",
) -> dict:
    """Read a page of flow nodes (including parameters and template links), edges or definitions.

    Set component to a component definition ID to inspect its inner graph. Templates are those of
    the palette, by origin: built-in (from the Duckpad release), customized (the project's version
    of a built-in) or custom (the project's own).
    """
    snapshot = reading(ctx, worktree).snapshot()
    bundle = snapshot["bundle"] or {}
    graph = bundle.get("components", {}).get(component, {}) if component else bundle.get("flow", {})
    if section in ("nodes", "edges"):
        items = graph.get(section, [])
    elif section == "components":
        items = [
            {"id": k, **{f: v.get(f) for f in ("name", "description", "inputs", "outputs", "parameters")}}
            for k, v in bundle.get("components", {}).items()
        ]
    else:
        templates = bundle.get("templates", {})
        items = [
            {"id": key, "origin": builtin_templates.origin(key, templates)}
            for key in builtin_templates.palette(templates)
        ]
    return page(items, offset, limit)


@tool(mcp="read")
def read_file(ctx: RunContext[Dependencies], path: str, offset: int = 0, worktree: str = "") -> dict:
    """Read saved SQL, README documentation, variables, extensions or another project definition.

    Paths are project file names, never server paths. Results have a character offset for pagination.
    """
    files = reading(ctx, worktree).snapshot()["files"]
    if path not in files:
        raise Problem("Project definition file not found", 404)
    return {"path": path, **text_page(files[path], offset)}


def text_page(text, offset):
    offset = max(0, offset)
    end = offset + 12000
    return {"text": text[offset:end], "next_offset": end if end < len(text) else None}


@tool(mcp="read")
def read_sql(
    ctx: RunContext[Dependencies],
    node: str = "",
    template: str = "",
    compiled: bool = False,
    offset: int = 0,
    worktree: str = "",
) -> dict:
    """Read saved SQL/Python code, or compiled SQL statements, without executing project code.

    A template the project does not hold is read from the built-ins of the Duckpad release.
    """
    branch = reading(ctx, worktree)
    if compiled:
        branch.require_results()
        return page(ctx.deps.services.engine.compile(branch.worktree, branch.environment, node), offset, 5)
    if template:
        path = template_path(template)
        if template in builtin_templates.BUILTINS and path not in branch.snapshot()["files"]:
            # The project holds no version of this built-in: its palette offers the release's code.
            return {
                "template": template,
                "origin": "built-in",
                **text_page(builtin_templates.BUILTINS[template], offset),
            }
    else:
        bundle = branch.snapshot()["bundle"]
        if bundle is None:
            raise Problem("Project files are invalid. Read their definition files with read_file.", 422)
        found, parent = find_node(bundle, node)
        if found.get("component"):
            raise Problem("This node is a component instance. Read the nodes of its component.", 422)
        path = (
            template_path(found["template"])
            if found.get("template")
            else code_path(found["id"], parent, found.get("language", "sql"))
        )
    return read_file(ctx, path, offset, worktree)


def searched(items, query):
    """The items whose text holds every word of the query, whatever its case."""
    words = query.casefold().split()

    def text(value):
        if isinstance(value, dict):
            return " ".join(text(v) for v in value.values())
        if isinstance(value, list):
            return " ".join(text(v) for v in value)
        return str(value)

    return [item for item in items if all(word in text(item).casefold() for word in words)]


@tool(mcp="read")
def read_documentation(
    ctx: RunContext[Dependencies],
    section: Literal["project", "nodes", "datasets", "columns", "effective_columns", "variables", "files"],
    offset: int = 0,
    limit: int = 20,
    query: str = "",
    worktree: str = "",
) -> dict:
    """Read project README, descriptions, variable declarations or definition file names.

    For business questions, read project for the overview, then datasets for the meaning and
    grain of each documented output. effective_columns is the data dictionary: each documented
    field with its node, node_name (the name people see), port, type, dataset description and
    business definition; inherited_from names the upstream column a definition comes from.
    Set query to keep the items that mention every word of a business term, column or node name.
    The columns section lists the authored descriptions grouped by output.
    For Duckpad syntax and product help use read_guide instead. Use read_variables to page a
    particular variable's usages before deleting it or changing its bindings.
    """
    branch = reading(ctx, worktree)
    snapshot = branch.snapshot()
    bundle = snapshot["bundle"] or {}
    if section == "files":
        items = [{"path": p} for p in snapshot["files"]]
    elif section == "variables":
        items = [
            {"name": k, **v}
            for k, v in variables.summary(bundle, ctx.deps.services.catalog.environment_names())[
                "declarations"
            ].items()
        ]
    elif section == "project":
        return read_file(ctx, "README.md", offset, worktree)
    elif section == "effective_columns":
        branch.require_results()
        engine = ctx.deps.services.engine
        sources = resolve_sources(engine, branch.worktree, branch.environment, snapshot)
        described = described_columns(
            engine, branch.worktree, branch.environment, snapshot, resolved_sources=sources
        )
        datasets = described_datasets(
            engine, branch.worktree, branch.environment, snapshot, resolved_sources=sources
        )
        types = column_types(engine, branch.worktree, branch.environment, snapshot)
        items = []
        for output in sorted(described):
            node, separator, port = output.rpartition(":")
            if not separator:
                continue
            for column, entry in sorted(described[output].items()):
                kind = types.get(output, {}).get(column)
                items.append(
                    {
                        "node": node,
                        "node_name": node_name(bundle, node),
                        "port": port,
                        "column": column,
                        **({"type": kind} if kind else {}),
                        "dataset_description": datasets.get(output, {}).get("description", ""),
                        **entry,
                    }
                )
    elif section == "nodes":
        items = [
            {"id": k, "node_name": node_name(bundle, k), "description": v}
            for k, v in documentation(bundle, "nodes").items()
        ]
    elif section == "datasets":
        # An output is documented under node:port, resolving project, shared and database descriptions.
        datasets = described_datasets(ctx.deps.services.engine, branch.worktree, branch.environment, snapshot)
        items = [
            {"id": k, "node_name": node_name(bundle, k.rpartition(":")[0]), **entry}
            for k, entry in datasets.items()
        ]
    else:
        items = [{"id": k, "description": v} for k, v in documentation(bundle, section).items()]
    return page(searched(items, query) if query.strip() else items, offset, limit)


@tool(mcp="read")
def read_variables(
    ctx: RunContext[Dependencies],
    name: str = "",
    section: Literal["declarations", "usages"] = "declarations",
    offset: int = 0,
    limit: int = 20,
    worktree: str = "",
) -> dict:
    """Read variable definitions, configured values by environment, or a page of references.

    Set name to inspect one variable. section=usages requires name and lists node bindings,
    expressions, file/destination paths and saved result-view filters, including undeclared names.
    Declarations include diagnostics and usage_count. Computed values are not read or executed.
    """
    bundle = reading(ctx, worktree).snapshot()["bundle"]
    if bundle is None:
        raise Problem("Project files are invalid", 422)
    if section == "usages":
        if not name:
            raise Problem("Choose a variable to inspect its usages", 422)
        return page(variables.usages(bundle).get(name, []), offset, limit)
    summary = variables.summary(bundle, ctx.deps.services.catalog.environment_names())
    if name and name not in summary["declarations"]:
        raise Problem("Variable not found", 404)
    used = variables.usages(bundle)
    items = [
        {
            "name": key,
            "definition": bundle["variables"][key],
            **{k: definition[k] for k in ("values", "errors", "warnings")},
            "usage_count": len(used.get(key, [])),
        }
        for key, definition in summary["declarations"].items()
        if not name or key == name
    ]
    return {**page(items, offset, limit), "file_error": summary["file_error"]}


@tool(mcp="read")
def read_schemas(
    ctx: RunContext[Dependencies],
    node: str = "",
    offset: int = 0,
    column_offset: int = 0,
    worktree: str = "",
) -> dict:
    """Read materialized output schemas and generation IDs, without reading any row values.

    Each output carries its node_name (the name people see), its dataset description and the
    business definition of its documented columns, including inherited ones. Set node to one
    node, or to a component instance to list the outputs of the nodes it contains.
    An output lists at most 50 columns: column_count is their total, and next_column_offset,
    passed as column_offset with the same node, lists the next ones.
    """
    column_offset = max(0, column_offset)
    branch = reading(ctx, worktree)
    branch.require_results()
    engine = ctx.deps.services.engine
    context = engine.pool.find(branch.worktree, branch.environment)
    if not context:
        return {"items": [], "next_offset": None}
    with context.lock:
        # Copies: the definitions below must not reach the retained schemas.
        items = [
            deepcopy(data.public())
            for data in context.datasets.values()
            if not node or data.node == node or data.node.startswith(node + "::")
        ]
    snapshot = branch.snapshot()
    bundle = snapshot["bundle"]
    sources = resolve_sources(engine, branch.worktree, branch.environment, snapshot)
    datasets = described_datasets(
        engine, branch.worktree, branch.environment, snapshot, resolved_sources=sources
    )
    described = described_columns(
        engine, branch.worktree, branch.environment, snapshot, resolved_sources=sources
    )
    for item in items:
        output = f"{item['node']}:{item['port']}"
        item["node_name"] = node_name(bundle, item["node"])
        if ds_entry := datasets.get(output):
            item["description"] = ds_entry["description"]
            if "source" in ds_entry:
                item["description_source"] = ds_entry["source"]
        count, end = len(item["columns"]), column_offset + MAX_COLUMNS
        item.update(
            columns=item["columns"][column_offset:end],
            column_count=count,
            next_column_offset=end if end < count else None,
        )
        for column in item["columns"]:
            if entry := described.get(output, {}).get(column["name"]):
                column["description"] = entry["description"]
                if "source" in entry:
                    column["description_source"] = entry["source"]
    return page(items, offset)


@tool(mcp="read")
def read_runs(ctx: RunContext[Dependencies], offset: int = 0, limit: int = 10, worktree: str = "") -> dict:
    """Read a page of a branch's run history, newest first: IDs, status, scope and timing.

    A run's scope is the node whose subtree ran, or null for a run of the whole project.

    Use inspect_run for a run's node outcomes, errors and messages. This does not launch or
    cancel executions.
    """
    branch = reading(ctx, worktree)
    user, _ = ctx.deps.check()
    items = [
        {
            k: r.get(k)
            for k in (
                "id",
                "environment",
                "scope",
                "entry_point",
                "status",
                "started",
                "finished",
                "duration",
                "commit",
            )
        }
        for r in ctx.deps.services.store.runs(user, branch.worktree, summary=True)
    ]
    return page(items, offset, limit)


@tool(mcp="read")
def search_project(
    ctx: RunContext[Dependencies], query: str, offset: int = 0, limit: int = 20, worktree: str = ""
) -> dict:
    """Search a branch's saved definitions and return matching file names and bounded line excerpts."""
    files = reading(ctx, worktree).snapshot()["files"]
    if not query.strip():
        return page([])
    items = [
        {"file": path, "line": number, "text": line[:500]}
        for path, text in files.items()
        for number, line in enumerate(text.splitlines(), 1)
        if query.casefold() in line.casefold()
    ]
    return page(items, offset, limit)


@tool(mcp="read")
def read_history(ctx: RunContext[Dependencies], offset: int = 0, limit: int = 20, worktree: str = "") -> dict:
    """Read a page of the Git commits of one branch only."""
    branch = reading(ctx, worktree)
    return ctx.deps.services.projects.versioning.history(
        branch.worktree, "HEAD", max(0, offset), max(1, min(20, limit))
    )


@tool(needs="data", mcp="read")
def preview_output(
    ctx: RunContext[Dependencies],
    node: str,
    port: str = "result",
    offset: int = 0,
    limit: int = 50,
    filter: str = "",
    columns: list[str] | None = None,
    column_offset: int = 0,
    worktree: str = "",
) -> dict:
    """Read a bounded page of existing output values. Never executes or launches the flow.

    A page holds at most 50 columns and 1,000 values, so a wide output returns fewer rows: pass
    columns to read only those the question needs. Follow next_offset for the next rows, and
    next_column_offset for the next columns of the same rows. For explain_value, copy this result's
    top-level `id` into `dataset` and a `rows[].id` into `row`; do not use the node ID as the dataset.

    Args:
        node: Node ID, with `instance::inner` paths for nodes inside components.
        port: Output port of the node, as listed by read_flow or read_schemas.
        offset: Row offset, starting at zero; pass next_offset for the next rows.
        limit: Maximum number of rows.
        filter: One SQL condition on any output columns, returned or not.
        columns: Exact column names to return, in output order; read_schemas lists them. Leave
            unset for every column; column_count is the number of columns to page through.
        column_offset: Offset in those columns; pass next_column_offset for the next ones.
        worktree: Another branch's worktree; leave empty for the open branch.
    """
    branch = reading(ctx, worktree)
    branch.require_results(data=True)
    engine = ctx.deps.services.engine
    _, dataset = engine.results.find_dataset(branch.worktree, branch.environment, node, port)
    names = [column["name"] for column in dataset.columns]
    if columns:
        unknown = [name for name in dict.fromkeys(columns) if name not in names]
        if unknown:
            raise Problem(
                f"Unknown columns: {', '.join(unknown[:10])}. Use exact names from read_schemas.", 422
            )
        wanted = set(columns)
        names = [name for name in names if name in wanted]
    column_offset = max(0, column_offset)
    if column_offset >= len(names):
        raise Problem(f"column_offset must be below column_count ({len(names)})", 422)
    shown = names[column_offset : column_offset + MAX_COLUMNS]
    maximum = ctx.deps.configuration.get()["max_rows"]
    result = engine.preview(
        branch.worktree,
        branch.environment,
        node,
        port,
        max(1, min(limit, maximum, MAX_CELLS // len(shown))),
        max(0, offset),
        sample=Sample(filter=filter),
        only=shown,
    )
    # Long values also bound the page: keep the rows that fit, at least one.
    size, rows = len(json.dumps(result["columns"])), []
    for row in result["rows"]:
        size += len(json.dumps(row, default=str))
        if rows and size > MAX_RESULT_CHARS:
            break
        rows.append(row)
    end, next_column = result["offset"] + len(rows), column_offset + len(shown)
    return {
        **{k: result[k] for k in ("id", "node", "port", "columns")},
        "rows": rows,
        **{k: result[k] for k in ("count", "filtered_count", "offset", "status")},
        "next_offset": end if end < result["filtered_count"] else None,
        "column_count": len(names),
        "column_offset": column_offset,
        "next_column_offset": next_column if next_column < len(names) else None,
    }


@tool(needs="data", mcp="read")
def aggregate_output(
    ctx: RunContext[Dependencies],
    node: str,
    measures: list[Measure],
    port: str = "result",
    group_by: list[str] | None = None,
    filter: str = "",
    order: list[list[str]] | None = None,
    offset: int = 0,
    limit: int = 50,
    worktree: str = "",
) -> dict:
    """Aggregate all matching rows of a materialized output without starting a run.

    Group by exact column names, or omit group_by for a single total. Each measure takes a
    function and column. Count without a column counts rows. Sort by [group key or measure
    name, asc or desc] pairs. Measure names default to function_column or count. Set alias
    to override one. The filter uses preview_output syntax and applies before grouping.
    Follow next_offset for more groups. Source columns include their business definitions.
    These ad hoc rows have no lineage. For a durable metric, use a SQL node and an approved run.
    """
    branch = reading(ctx, worktree)
    branch.require_results(data=True)
    engine = ctx.deps.services.engine
    result = engine.aggregate(
        branch.worktree,
        branch.environment,
        node,
        port,
        group_by or [],
        measures,
        filter,
        order or [],
        min(limit, ctx.deps.configuration.get()["max_rows"]),
        offset,
    )
    if not result["source_columns"]:
        return result
    described = described_columns(engine, branch.worktree, branch.environment, branch.snapshot())
    definitions = described.get(f"{node}:{port}", {})
    for name, column in result["source_columns"].items():
        column.update(definitions.get(name, {}))
    return result


@tool(mcp="read")
def explain_column(
    ctx: RunContext[Dependencies],
    node: str,
    column: str,
    port: str = "result",
    offset: int = 0,
    worktree: str = "",
) -> dict:
    """Explain a column's origin from saved SQL without reading data or running the flow.

    Returns a bounded page of steps, expressions, source columns, row-selection conditions
    and explicit limitations, each with the column's business definition when it has one.
    Follow next_offset for remaining steps. Works with data access off.

    Args:
        node: Node ID, with `instance::inner` paths for nodes inside components.
        column: Exact output column name.
        port: Output port of the node, as listed by read_flow or read_schemas.
        offset: Step page offset, starting at zero.
        worktree: Another branch's worktree; leave empty for the open branch.
    """
    branch = reading(ctx, worktree)
    branch.require_results()
    engine, snapshot = ctx.deps.services.engine, branch.snapshot()
    result = engine.column_lineage.describe(
        branch.worktree, branch.environment, node, port, column, snapshot=snapshot
    )
    # A step that carries a column unchanged means what its upstream definition says.
    described = described_columns(engine, branch.worktree, branch.environment, snapshot)
    for step in result.get("steps", []):
        entry = described.get(f"{step['node']}:{step['port']}", {}).get(step["column"])
        if entry and not step.get("description"):
            step.update(entry)
    return {
        "node": node,
        "column": column,
        "root": result.get("root"),
        "complete": result.get("complete", False),
        "outputs": result["outputs"] if not result.get("root") else [],
        **page(result.get("steps", []), offset, 20),
    }


@tool(mcp="read")
def column_impact(
    ctx: RunContext[Dependencies],
    node: str,
    column: str,
    port: str = "result",
    offset: int = 0,
    worktree: str = "",
) -> dict:
    """Explain what renaming or changing a column affects, without reading data.

    Returns references to edit, outputs that follow automatically, derived columns,
    exports, unaffected nodes and manual checks. Follow next_offset in each group.
    Use this before answering what a column rename would break.
    """
    from ..column_impact import inspect

    branch = reading(ctx, worktree)
    branch.require_results()
    result, _ = inspect(
        ctx.deps.services.engine,
        branch.worktree,
        branch.environment,
        node,
        port,
        column,
        snapshot=branch.snapshot(),
    )
    groups = ("edit", "follows", "derived", "exports", "manual", "unaffected", "mentions")
    return {
        "node": node,
        "port": port,
        "column": column,
        "source": result["source"],
        "complete": result["complete"],
        **{group: page(result[group], offset, 20) for group in groups},
    }


@tool(needs="data", mcp="read")
def trace_row(
    ctx: RunContext[Dependencies],
    dataset: str,
    row: int,
    offset: int = 0,
    worktree: str = "",
) -> dict:
    """Follow a captured row downstream to explain why it is missing from an output.

    First find the source row with preview_output and its filter, then copy id and rows[].id.
    Returns a verdict, kept/discarded/grouped/duplicated/written steps and explicit limits.
    Only one produced row is followed at each step. Never runs the pipeline or reads external sources.
    Follow next_offset for remaining steps. Requires the assistant's data-reading permission.
    """
    from ..row_impact import trace

    branch = reading(ctx, worktree)
    branch.require_results(data=True)
    result = trace(
        ctx.deps.services.engine,
        branch.worktree,
        branch.environment,
        dataset,
        row,
        page_size=min(5, ctx.deps.configuration.get()["max_rows"]),
    )
    # Keep values within the same per-response budget as preview_output/explain_value.
    selected = page(result.pop("steps"), offset, 20)
    remaining = ctx.deps.configuration.get()["max_rows"]
    for step in selected["items"]:
        if "rows" in step:
            step["rows"] = step["rows"][:remaining]
            remaining -= len(step["rows"])
    return {**result, **selected}


@tool(needs="data", mcp="read")
def explain_value(
    ctx: RunContext[Dependencies],
    dataset: str,
    row: int,
    column: str,
    offset: int = 0,
    group: str | None = None,
    context_values: bool = False,
    worktree: str = "",
) -> dict:
    """Explain a value using its materialized generation and row ID. Follow contributions recursively.

    Contributions are paginated; this never runs project SQL or reopens source connections.

    Args:
        dataset: Exact generation ID from preview_output.id or a contribution's dataset
            (starts with data_). Never a node ID, port, region or table name.
        row: Stable rows[].id from preview_output or row ID from a contribution, not a page offset.
        column: Exact output column name to explain.
        offset: Contribution page offset, starting at zero.
        group: Only an exact groups[].key returned by an earlier explanation of a COUNT(DISTINCT ...)
            value, whose groups list its distinct values. Leave unset for the first call and for
            ordinary aggregates such as SUM.
        context_values: Include values that influenced row selection when available.
        worktree: The worktree passed to the preview_output call that returned the dataset.
    """
    branch = reading(ctx, worktree)
    branch.require_results(data=True)
    if not dataset.startswith("data_"):
        raise Problem("Use the exact generation ID from preview_output.id as dataset, not the node ID.")
    if group is not None:
        try:
            json.loads(group)
        except ValueError:
            raise Problem(
                "Use an exact groups[].key returned by explain_value, or leave group unset."
            ) from None
    result = ctx.deps.services.lineage.explain(
        branch.worktree,
        branch.environment,
        dataset,
        row,
        column,
        max(0, offset),
        group=group,
        context_values=context_values,
        page_size=ctx.deps.configuration.get()["max_rows"],
    )
    remaining = ctx.deps.configuration.get()["max_rows"]
    for field in ("contributions", "groups", "context"):
        if field in result:
            result[field] = result[field][:remaining]
            remaining -= len(result[field])
    result["page_size"] = min(5, ctx.deps.configuration.get()["max_rows"])
    return bounded_explanation(result)


def cited_columns(value, found):
    """The (dataset, column) pairs an explanation names: its cell, contributions and context."""
    if isinstance(value, dict):
        if isinstance(value.get("dataset"), str) and isinstance(value.get("column"), str):
            found.add((value["dataset"], value["column"]))
        for item in value.values():
            cited_columns(item, found)
    elif isinstance(value, list):
        for item in value:
            cited_columns(item, found)
    return found


def bounded_explanation(result):
    """Keep an explanation within a tool result's budget, whatever the width of its sources.

    The node's SQL keeps its beginning, each source table lists only the columns the explanation
    cites with its column_count, and Python parents list their first columns.
    """
    sql = result.get("sql")
    if isinstance(sql, str) and len(sql) > MAX_TEXT_CHARS:
        result["sql"] = sql[:MAX_TEXT_CHARS] + "… [truncated; read_sql shows the node's code]"
    cited = cited_columns(result, set())
    for table in result.get("tables", []):
        table["column_count"] = len(table["columns"])
        table["columns"] = [c for c in table["columns"] if (table["dataset"], c["name"]) in cited]
    for parent in result.get("parents", []):
        parent["column_count"] = len(parent["columns"])
        parent["columns"] = parent["columns"][:MAX_COLUMNS]
        parent["rows"] = [{**row, "values": row["values"][:MAX_COLUMNS]} for row in parent["rows"]]
    return result
