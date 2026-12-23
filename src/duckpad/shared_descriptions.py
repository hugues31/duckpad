"""Shared resource descriptions, source resource matching, and three-tier resolution.

Descriptions of a connection-backed table or file follow the resource across projects:
1. project text in `documentation.json`;
2. shared description kept with the connection in the instance database;
3. cached database comment (`COMMENT ON`) read with the schema.

Reading pages never queries external databases.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Literal

import sqlglot
from sqlglot import exp

from . import variables
from .column_analysis import Incomplete, analyze
from .components import expand_for
from .graph import connection_references
from .project_schema import documentation
from .reshape import identifier_key
from .sql_groups import parse_query
from .templates import (
    REFERENCE,
    URI,
    execution_blocks,
    is_check,
    is_cte_reference,
    is_option,
    is_project_files,
    render_path,
)
from .types import Connections, Record
from .util import Problem, literal, qi
from .value_types import base_type, type_argument

if TYPE_CHECKING:
    from .engine import Engine

ResourceKind = Literal["table", "file"]
Origin = Literal["project", "shared", "database"]

# Placeholder prefixes used when statically parsing a source node's SQL without touching credentials.
_CONN_PREFIX = "__dp_conn_"
_FILE_PREFIX = "__dp_file_"
_INPUT_PREFIX = "__dp_in_"
_OUTPUT_PREFIX = "__dp_out_"
_SRC_TABLE = "__dp_src__"


@dataclass(frozen=True)
class ResourceKey:
    """Canonical identity of a table/view or file under a connection."""

    connection: str
    kind: ResourceKind
    schema: str
    name: str

    @property
    def display_name(self) -> str:
        if self.kind == "table" and self.schema:
            return f"{self.schema}.{self.name}"
        return self.name


@dataclass
class OutputBinding:
    """A source output bound to a single connection resource and its passthrough columns."""

    resource: ResourceKey
    # True when every column of the output carries its source column unchanged under the same name.
    all_passthrough: bool
    # Output column name -> source resource column name (when `all_passthrough` is False).
    passthrough: dict[str, str]

    def source_column(self, output_column: str) -> str | None:
        if self.all_passthrough:
            return output_column
        return self.passthrough.get(output_column)


def _clean_relative_path(path: str) -> str:
    """Normalize a relative storage path to POSIX slashes without redundant segments."""
    parts = [part for part in path.replace("\\", "/").split("/") if part and part != "."]
    return "/".join(parts)


def normalize_storage_path(raw_path: str, root: str = "") -> str:
    """Normalize a storage resource path relative to the connection's environment root."""
    text = raw_path.strip()
    if not text:
        return ""
    root = (root or "").strip()
    if URI.match(text):
        if root and URI.match(root):
            prefix = root.rstrip("/") + "/"
            if text.startswith(prefix):
                return _clean_relative_path(text[len(prefix) :])
        return text.rstrip("/")
    candidate = Path(text)
    if candidate.is_absolute():
        if root and not URI.match(root):
            with suppress(OSError, ValueError):
                rel = candidate.expanduser().resolve().relative_to(Path(root).expanduser().resolve())
                return _clean_relative_path(rel.as_posix())
        return text.replace("\\", "/")
    return _clean_relative_path(text)


def _default_database_schema(connector: str) -> str:
    return "public" if connector == "postgres" else "main"


def _connection_meta(engine: Engine, reference: str, environment: str) -> Record | None:
    """Non-secret connection metadata needed to identify a resource, without resolving secrets."""
    connection = engine.store.get("connection", reference)
    if not connection:
        return None
    definition = engine.catalog.connector(connection["connector"]) or {}
    family = definition.get("family")
    if family not in ("database", "storage"):
        return None
    env_values = connection.get("environments", {}).get(environment, {})
    root = env_values.get("root")
    if root is None:
        for param in definition.get("parameters", []):
            if param.get("name") == "root":
                root = param.get("default", "")
                break
    return {
        "id": connection["id"],
        "name": connection["name"],
        "connector": connection["connector"],
        "family": family,
        "description_editors": connection.get("description_editors", "editors"),
        "root": root if isinstance(root, str) else "",
    }


def _extract_reader_literal(function: exp.Expression) -> str | None:
    """Return the single string literal path read by a table function, or None if not a single resource."""
    arguments = [
        value
        for values in function.args.values()
        for value in (values if isinstance(values, list) else [values])
        if isinstance(value, exp.Expression)
    ]
    positional = [arg for arg in arguments if not is_option(arg)]
    if len(positional) != 1:
        return None
    target = positional[0]
    if isinstance(target, exp.Array):
        if len(target.expressions) != 1:
            return None
        target = target.expressions[0]
    if isinstance(target, exp.Literal) and target.is_string:
        return str(target.this)
    return None


def _is_trivial_select_star(tree: exp.Expression, source_table: exp.Table) -> bool:
    """Whether `tree` is `SELECT * FROM <source_table>` (optionally with WHERE/ORDER/LIMIT/QUALIFY)."""
    if not isinstance(tree, exp.Select):
        return False
    if tree.args.get("with_") or tree.args.get("joins") or tree.args.get("group"):
        return False
    if len(tree.expressions) != 1 or not isinstance(tree.expressions[0], exp.Star):
        return False
    star = tree.expressions[0]
    if star.args.get("except_") or star.args.get("replace") or star.args.get("rename"):
        return False
    from_clause = tree.args.get("from_")
    return from_clause is not None and from_clause.this is source_table


def _source_passthrough(
    tree: exp.Expression,
    source_table: exp.Table,
    known_columns: list[str],
    extra_columns: set[str],
) -> tuple[bool, dict[str, str]]:
    """Determine whether all columns pass through unchanged, or map each passthrough output column."""
    if _is_trivial_select_star(tree, source_table):
        return True, {}

    # Rewrite the single external scan to a synthetic local table so column_analysis can analyze it.
    rewritten = tree.copy()
    targets = [
        tbl
        for tbl in rewritten.find_all(exp.Table)
        if tbl.sql(dialect="duckdb") == source_table.sql(dialect="duckdb")
    ]
    if len(targets) != 1:
        return False, {}
    target = targets[0]
    alias = target.args.get("alias")
    replacement = exp.Table(
        this=exp.to_identifier(_SRC_TABLE, quoted=True),
        alias=alias.copy() if alias else None,
    )
    target.replace(replacement)

    has_star = any(rewritten.find_all(exp.Star))
    referenced = [col.name for col in rewritten.find_all(exp.Column) if col.name]
    excluded: list[str] = []
    for star in rewritten.find_all(exp.Star):
        excluded.extend(
            item.name
            for item in star.args.get("except_") or []
            if isinstance(item, (exp.Column, exp.Identifier))
        )
    candidates: dict[str, str] = {}
    for name in [*known_columns, *sorted(extra_columns), *referenced, *excluded]:
        if name and name not in candidates:
            candidates[name] = "UNKNOWN"
    if has_star and not (known_columns or extra_columns):
        return False, {}
    if not candidates:
        return False, {}

    try:
        analyzed = analyze(
            rewritten.sql(dialect="duckdb"),
            {_SRC_TABLE: candidates},
            output_names=known_columns or None,
        )
    except (Incomplete, sqlglot.errors.SqlglotError, KeyError, IndexError, ValueError):
        return False, {}

    # Preserve canonical casing from known resource columns when the query wrote another case.
    canonical = {identifier_key(col): col for col in extra_columns}
    passthrough: dict[str, str] = {}
    for item in analyzed:
        if item["passthrough"] and len(item["refs"]) == 1 and item["refs"][0][0] == _SRC_TABLE:
            raw_source = item["refs"][0][1]
            source_col = canonical.get(identifier_key(raw_source), raw_source)
            passthrough[item["name"]] = source_col
    return False, passthrough


def _render_block_for_analysis(
    node: Record,
    block_sql: str,
    meta_by_ref: dict[str, Record],
    earlier_outputs: set[str],
) -> tuple[str | None, dict[str, Record], dict[str, ResourceKey | None]]:
    """Substitute template placeholders so sqlglot can identify external resources without secrets."""
    parsed = node["parsed"]
    params = node.get("params", {})
    values = {p["name"]: params.get(p["name"], p.get("default")) for p in parsed["parameters"]}
    expr_vars = variables.expression_values(node)
    bound = node.get("variables") or {}

    conn_tokens: dict[str, Record] = {}
    file_tokens: dict[str, ResourceKey | None] = {}
    substitutions: dict[str, str] = {port: qi(_INPUT_PREFIX + port) for port in parsed["inputs"]} | {
        port: qi(_OUTPUT_PREFIX + port) for port in earlier_outputs
    }

    for param in parsed["parameters"]:
        name = param["name"]
        kind = base_type(param["type"])
        argument = type_argument(param["type"])
        value = values.get(name)
        if isinstance(value, dict) and "$var" in value:
            # Unresolved variable reference: cannot identify the resource in this environment.
            return None, conn_tokens, file_tokens
        if kind == "connection":
            if is_project_files(value):
                substitutions[name] = ""
            elif isinstance(value, str) and value in meta_by_ref:
                token = _CONN_PREFIX + value
                conn_tokens[token] = meta_by_ref[value]
                substitutions[name] = qi(token)
            else:
                return None, conn_tokens, file_tokens
        elif kind in ("schema_name", "table_name"):
            if not isinstance(value, str) or not value.strip():
                return None, conn_tokens, file_tokens
            substitutions[name] = qi(value)
        elif kind == "file":
            token = _FILE_PREFIX + name
            ref = values.get(argument) if argument else None
            if is_project_files(ref):
                file_tokens[token] = None
            elif isinstance(ref, str) and ref in meta_by_ref and meta_by_ref[ref]["family"] == "storage":
                raw = str(value or "")
                binding = bound.get(name)
                try:
                    if binding is not None and binding.get("source") == "node":
                        if "value" not in binding:
                            return None, conn_tokens, file_tokens
                        raw = render_path(
                            name, "{{ var." + binding["name"] + " }}", {binding["name"]: binding}
                        )
                    elif binding is None and ("{{" in raw or "}}" in raw):
                        raw = render_path(name, raw, expr_vars)
                except Problem:
                    return None, conn_tokens, file_tokens
                norm = normalize_storage_path(raw, meta_by_ref[ref]["root"])
                if not norm:
                    return None, conn_tokens, file_tokens
                file_tokens[token] = ResourceKey(ref, "file", "", norm)
            else:
                file_tokens[token] = None
            substitutions[name] = literal(token)
        elif kind == "boolean":
            substitutions[name] = "true" if value else "false"
        elif kind == "number":
            substitutions[name] = str(value if isinstance(value, (int, float)) else 0)
        elif kind == "schema":
            substitutions[name] = "{}"
        elif kind == "keyword":
            substitutions[name] = str(value or "")
        elif kind == "identifier":
            substitutions[name] = qi(str(value or "id"))
        elif kind in ("expression", "expressions"):
            substitutions[name] = str(value or "NULL")
        else:
            substitutions[name] = literal(str(value or ""))

    rendered = REFERENCE.sub(lambda match: substitutions.get(match[1], "NULL"), block_sql)
    return rendered, conn_tokens, file_tokens


def _extract_single_resource(
    tree: exp.Expression,
    conn_tokens: dict[str, Record],
    file_tokens: dict[str, ResourceKey | None],
) -> tuple[ResourceKey, exp.Table] | None:
    """Return `(ResourceKey, table_ast)` when `tree` reads exactly one connection resource and no flow inputs."""
    found: list[tuple[ResourceKey, exp.Table]] = []
    for table in tree.find_all(exp.Table):
        if is_cte_reference(table):
            continue
        if isinstance(table.this, (exp.GenerateSeries, exp.ExplodingGenerateSeries)):
            # Mixing a generator with an external table is not a single resource.
            return None
        if isinstance(table.this, exp.Identifier):
            name = table.name
            if not table.catalog and not table.db and name.startswith((_INPUT_PREFIX, _OUTPUT_PREFIX)):
                # Reads an upstream flow input or an earlier output of the same node.
                return None
            if table.catalog in conn_tokens and table.db:
                meta = conn_tokens[table.catalog]
                if meta["family"] != "database":
                    return None
                found.append((ResourceKey(meta["id"], "table", table.db, name), table))
            elif not table.catalog and table.db in conn_tokens:
                meta = conn_tokens[table.db]
                if meta["family"] != "database":
                    return None
                schema = _default_database_schema(meta["connector"])
                found.append((ResourceKey(meta["id"], "table", schema, name), table))
            else:
                return None
        else:
            path_token = _extract_reader_literal(table.this)
            if path_token is None or path_token not in file_tokens:
                return None
            resource = file_tokens[path_token]
            if resource is None:
                # Project file upload: no connection, descriptions stay in the project.
                return None
            found.append((resource, table))
    if len(found) != 1:
        return None
    return found[0]


def database_tables_in_node(node: Record, captured: Connections) -> list[tuple[str, str, str, str]]:
    """Return distinct `(connection_id, alias, schema, table)` read by a database SQL source node.

    Used during source runs to refresh cached database comments while the connection is attached.
    """
    if node.get("language") == "python" or node.get("muted") or node.get("error"):
        return []
    db_refs = {
        ref: {
            "id": ref,
            "name": conn["name"],
            "connector": conn["definition"].get("id", ""),
            "family": conn["definition"].get("family"),
            "root": "",
            "alias": conn["alias"],
        }
        for ref, conn in captured.items()
        if conn["definition"].get("family") == "database"
    }
    if not db_refs:
        return []
    found: list[tuple[str, str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    earlier: set[str] = set()
    for block in execution_blocks(node["parsed"]):
        output = block.get("output")
        if is_check(block) or not output:
            continue
        rendered, conn_tokens, _ = _render_block_for_analysis(node, block["sql"], db_refs, earlier)
        earlier.add(output)
        if not rendered:
            continue
        try:
            tree = parse_query(rendered)
        except (Problem, sqlglot.errors.SqlglotError):
            continue
        for table in tree.find_all(exp.Table):
            if is_cte_reference(table) or not isinstance(table.this, exp.Identifier):
                continue
            if table.catalog in conn_tokens and table.db:
                meta = conn_tokens[table.catalog]
                key = (meta["id"], table.db, table.name)
                if key not in seen:
                    seen.add(key)
                    found.append((meta["id"], meta["alias"], table.db, table.name))
            elif not table.catalog and table.db in conn_tokens:
                meta = conn_tokens[table.db]
                schema = _default_database_schema(meta["connector"])
                key = (meta["id"], schema, table.name)
                if key not in seen:
                    seen.add(key)
                    found.append((meta["id"], meta["alias"], schema, table.name))
    return found


def storage_file_outputs_in_node(node: Record, captured: Connections) -> list[tuple[str, str, str]]:
    """Return `(output_port, connection_id, normalized_file_path)` for single-file passthrough outputs.

    Used after source runs to cache discovered file column schemas for the Data Catalog.
    """
    if node.get("language") == "python" or node.get("muted") or node.get("error"):
        return []
    storage_refs = {
        ref: {
            "id": ref,
            "name": conn["name"],
            "connector": conn["definition"].get("id", ""),
            "family": conn["definition"].get("family"),
            "root": conn["values"].get("root", "") if isinstance(conn["values"].get("root"), str) else "",
        }
        for ref, conn in captured.items()
        if conn["definition"].get("family") == "storage"
    }
    if not storage_refs:
        return []
    found: list[tuple[str, str, str]] = []
    earlier: set[str] = set()
    for block in execution_blocks(node["parsed"]):
        output = block.get("output")
        if is_check(block) or not output:
            continue
        rendered, conn_tokens, file_tokens = _render_block_for_analysis(
            node, block["sql"], storage_refs, earlier
        )
        earlier.add(output)
        if not rendered:
            continue
        try:
            tree = parse_query(rendered)
        except (Problem, sqlglot.errors.SqlglotError):
            continue
        if not isinstance(tree, (exp.Query, exp.Pivot)):
            continue
        single = _extract_single_resource(tree, conn_tokens, file_tokens)
        if single is None:
            continue
        resource, source_table = single
        if resource.kind == "file" and _is_trivial_select_star(tree, source_table):
            found.append((output, resource.connection, resource.name))
    return found


def _extract_source_queries(
    engine: Engine,
    worktree: str,
    environment: str,
    bundle: Record,
    granted: set[str],
) -> tuple[dict[str, tuple[ResourceKey, exp.Expression, exp.Table]], dict[str, Record]]:
    """Expand the flow and parse every single-resource source query once."""
    computed = engine.pool.computed(worktree, environment, bundle)
    try:
        nodes, _, _ = expand_for(bundle, environment, computed=computed, tolerant=True)
    except Problem:
        return {}, {}

    referenced = {ref for node in nodes.values() for ref in connection_references(node) if ref in granted}
    meta_by_ref = {
        ref: meta for ref in referenced if (meta := _connection_meta(engine, ref, environment)) is not None
    }
    if not meta_by_ref:
        return {}, {}

    extracted: dict[str, tuple[ResourceKey, exp.Expression, exp.Table]] = {}
    for key, node in nodes.items():
        if node.get("language") == "python" or node.get("muted") or node.get("error"):
            continue
        if not any(ref in meta_by_ref for ref in connection_references(node)):
            continue
        earlier: set[str] = set()
        for block in execution_blocks(node["parsed"]):
            output = block.get("output")
            if is_check(block) or not output:
                continue
            rendered, conn_tokens, file_tokens = _render_block_for_analysis(
                node, block["sql"], meta_by_ref, earlier
            )
            earlier.add(output)
            if not rendered:
                continue
            try:
                tree = parse_query(rendered)
            except (Problem, sqlglot.errors.SqlglotError):
                continue
            if not isinstance(tree, (exp.Query, exp.Pivot)):
                continue
            found = _extract_single_resource(tree, conn_tokens, file_tokens)
            if found is None:
                continue
            resource, source_table = found
            extracted[f"{key}:{output}"] = (resource, tree, source_table)
    return extracted, meta_by_ref


class SharedDescriptions:
    """Resolve and update connection-backed shared descriptions with project visibility checks."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._lock = RLock()
        # (worktree, revision, environment, config_rev) -> frozenset[ResourceKey]
        self._project_resources_cache: OrderedDict[tuple[str, str, str, int], frozenset[ResourceKey]] = (
            OrderedDict()
        )
        # (worktree, revision, environment, config_rev) -> dict[ResourceKey, list[Record]]
        self._worktree_source_details_cache: OrderedDict[
            tuple[str, str, str, int], dict[ResourceKey, list[Record]]
        ] = OrderedDict()

    def granted_connections(self, project: str) -> set[str]:
        if not self.engine.enforce_access:
            return {c["id"] for c in self.engine.store.all("connection")}
        return set(self.engine.access.record(project)["connections"])

    def can_edit(self, user: Record | None, project: str, connection_meta: Record) -> tuple[bool, str | None]:
        """Whether `user` can edit shared descriptions on `connection_meta` from `project`, and why not."""
        if user is None:
            return False, None
        if user["role"] == "admin":
            return True, None
        role = self.engine.access.role(user, project)
        if role not in ("editor", "admin"):
            return False, "project_role"
        if connection_meta["description_editors"] == "admins":
            return False, "admins_only"
        return True, None

    def _worktree_resources(
        self, worktree: str, environment: str, project: str, granted: set[str]
    ) -> frozenset[ResourceKey]:
        """Cached set of resources read by a project's worktree in `environment`."""
        try:
            snapshot = self.engine.projects.snapshot(worktree, committed=True, shared=True)
        except Problem:
            return frozenset()
        bundle = snapshot.get("bundle")
        if not bundle:
            return frozenset()
        cache_key = (
            worktree,
            snapshot["revision"],
            environment,
            self.engine.store.configuration_revision,
        )
        with self._lock:
            cached = self._project_resources_cache.get(cache_key)
            if cached is not None:
                self._project_resources_cache.move_to_end(cache_key)
                return cached
        extracted, _ = _extract_source_queries(self.engine, worktree, environment, bundle, granted)
        resources = frozenset(resource for resource, _, _ in extracted.values())
        with self._lock:
            self._project_resources_cache[cache_key] = resources
            while len(self._project_resources_cache) > 256:
                self._project_resources_cache.popitem(last=False)
        return resources

    def worktree_source_details(
        self, worktree: str, environment: str, project: str, granted: set[str]
    ) -> dict[ResourceKey, list[Record]]:
        """Cached per-resource source node bindings and local project overrides for a worktree."""
        try:
            snapshot = self.engine.projects.snapshot(worktree, committed=True, shared=True)
        except Problem:
            return {}
        bundle = snapshot.get("bundle")
        if not bundle:
            return {}
        cache_key = (
            worktree,
            snapshot["revision"],
            environment,
            self.engine.store.configuration_revision,
        )
        with self._lock:
            cached = self._worktree_source_details_cache.get(cache_key)
            if cached is not None:
                self._worktree_source_details_cache.move_to_end(cache_key)
                return cached
        extracted, _ = _extract_source_queries(self.engine, worktree, environment, bundle, granted)
        proj_datasets = documentation(bundle, "datasets")
        proj_columns = documentation(bundle, "columns")
        flow_nodes = {
            node["id"]: node
            for node in (bundle.get("flow") or {}).get("nodes", [])
            if isinstance(node, dict) and isinstance(node.get("id"), str)
        }
        details: dict[ResourceKey, list[Record]] = {}
        for output_key, (resource, tree, source_table) in extracted.items():
            node_id, _, output_port = output_key.rpartition(":")
            proj_ds = proj_datasets.get(output_key, "")
            proj_cols = proj_columns.get(output_key, {})
            all_pass, passthrough = _source_passthrough(tree, source_table, list(proj_cols.keys()), set())
            mapped_col_overrides: dict[str, str] = {}
            for out_col, text in proj_cols.items():
                if not text:
                    continue
                src_col = out_col if all_pass else passthrough.get(out_col)
                if src_col:
                    mapped_col_overrides[src_col] = text
            root_id = node_id.split("/", 1)[0]
            raw_node = flow_nodes.get(root_id, {})
            label = raw_node.get("label") if isinstance(raw_node.get("label"), str) else ""
            node_label = label.strip() or node_id
            details.setdefault(resource, []).append(
                {
                    "node_id": node_id,
                    "node_label": node_label,
                    "output_port": output_port,
                    "project_dataset_description": proj_ds,
                    "project_column_descriptions": mapped_col_overrides,
                }
            )
        with self._lock:
            self._worktree_source_details_cache[cache_key] = details
            while len(self._worktree_source_details_cache) > 256:
                self._worktree_source_details_cache.popitem(last=False)
        return details

    def _readers_for_resources(
        self,
        resources: set[ResourceKey],
        environment: str,
        current_project: str,
        user: Record | None,
    ) -> dict[ResourceKey, Record]:
        """For each resource, compute total reading projects, visible other projects, and hidden count."""
        if not resources:
            return {}
        visible_ids = (
            {p["id"] for p in self.engine.store.visible_projects(user)} if user is not None else set()
        )
        by_connection: dict[str, list[ResourceKey]] = {}
        for resource in resources:
            by_connection.setdefault(resource.connection, []).append(resource)

        result: dict[ResourceKey, Record] = {}
        for conn_id, conn_resources in by_connection.items():
            projects = (
                self.engine.store.projects_with_connection(conn_id)
                if self.engine.enforce_access
                else self.engine.store.all("project")
            )
            readers: dict[ResourceKey, list[Record]] = {r: [] for r in conn_resources}
            for project in projects:
                if project["id"] == current_project:
                    # Current project is known to read all resources of the open worktree.
                    for r in conn_resources:
                        readers[r].append(project)
                    continue
                proj_resources = self._worktree_resources(
                    project["main"], environment, project["id"], {conn_id}
                )
                for r in conn_resources:
                    if r in proj_resources:
                        readers[r].append(project)
            for r, proj_list in readers.items():
                others = [p for p in proj_list if p["id"] != current_project]
                visible_others = [
                    {"id": p["id"], "name": p["name"]} for p in others if p["id"] in visible_ids
                ]
                hidden_others = len(others) - len(visible_others)
                result[r] = {
                    "project_count": len(proj_list),
                    "other_projects": visible_others,
                    "hidden_other_projects": hidden_others,
                }
        return result

    def resolve_worktree(
        self,
        worktree: str,
        environment: str,
        snapshot: Record,
        *,
        user: Record | None = None,
        include_readers: bool = False,
    ) -> dict[str, Record]:
        """Resolve source bindings, dataset descriptions, and column descriptions for `snapshot`.

        Returns `{output_key: {"resource": ..., "all_passthrough": bool, "passthrough_columns": {...},
        "dataset": {...}, "columns": {...}}}` for every output backed by a granted connection.
        """
        bundle = snapshot.get("bundle")
        if not bundle:
            return {}
        project = snapshot["worktree"]["project"]
        granted = self.granted_connections(project)
        if not granted:
            return {}

        # Gather retained schemas so custom SQL sources with `*` can expand columns.
        known_schemas: dict[tuple[str, str], list[str]] = {}
        context = self.engine.pool.find(worktree, environment)
        if context is not None:
            with context.lock:
                for node_id, ports in context.outputs.items():
                    for port, dataset in ports.items():
                        known_schemas[(node_id, port)] = [c["name"] for c in dataset.columns]

        # Expand and parse source queries once, then load shared descriptions and DB comments in bulk.
        extracted, meta_by_ref = _extract_source_queries(self.engine, worktree, environment, bundle, granted)
        if not extracted:
            return {}

        conn_ids = sorted({resource.connection for resource, _, _ in extracted.values()})
        shared_rows = self.engine.store.shared_descriptions_for_connections(conn_ids)
        comment_rows = self.engine.store.database_comments_for_connections(conn_ids, environment)

        shared_resource: dict[ResourceKey, Record] = {}
        shared_columns: dict[ResourceKey, dict[str, Record]] = {}
        resource_col_names: dict[ResourceKey, set[str]] = {}
        for row in shared_rows:
            rkey = ResourceKey(
                row["connection"], row["resource_kind"], row["schema_name"], row["resource_name"]
            )
            if row["target_kind"] == "resource":
                shared_resource[rkey] = row
            else:
                shared_columns.setdefault(rkey, {})[row["column_name"]] = row
                resource_col_names.setdefault(rkey, set()).add(row["column_name"])

        db_resource: dict[ResourceKey, str] = {}
        db_columns: dict[ResourceKey, dict[str, str]] = {}
        for row in comment_rows:
            rkey = ResourceKey(row["connection"], "table", row["schema_name"], row["table_name"])
            if row["target_kind"] == "resource":
                db_resource[rkey] = row["comment"]
            else:
                db_columns.setdefault(rkey, {})[row["column_name"]] = row["comment"]
                resource_col_names.setdefault(rkey, set()).add(row["column_name"])

        # Reuse the parsed ASTs for passthrough analysis with all known schema, shared, and DB columns.
        bindings: dict[str, OutputBinding] = {}
        for output_key, (resource, tree, source_table) in extracted.items():
            node_id, _, port = output_key.rpartition(":")
            known = known_schemas.get((node_id, port), [])
            extra = resource_col_names.get(resource, set())
            all_pass, passthrough = _source_passthrough(tree, source_table, known, extra)
            bindings[output_key] = OutputBinding(
                resource=resource,
                all_passthrough=all_pass,
                passthrough=passthrough,
            )

        readers = (
            self._readers_for_resources({b.resource for b in bindings.values()}, environment, project, user)
            if include_readers
            else {}
        )
        project_datasets = documentation(bundle, "datasets")
        project_columns = documentation(bundle, "columns")
        read_only = bool(snapshot["worktree"].get("read_only"))

        resolved: dict[str, Record] = {}
        for output_key, binding in bindings.items():
            rkey = binding.resource
            meta = meta_by_ref[rkey.connection]
            can_edit, edit_reason = (False, "read_only") if read_only else self.can_edit(user, project, meta)
            resource_info: Record = {
                "connection": rkey.connection,
                "connection_name": meta["name"],
                "kind": rkey.kind,
                "schema": rkey.schema,
                "name": rkey.name,
                "can_edit_shared": can_edit,
                "edit_reason": edit_reason,
                **readers.get(rkey, {}),
            }

            proj_ds = project_datasets.get(output_key, "")
            shared_ds = shared_resource.get(rkey, {}).get("description", "")
            db_ds = db_resource.get(rkey, "")
            ds_text, ds_origin = _resolve_three_tier(proj_ds, shared_ds, db_ds)
            dataset_entry: Record = {
                "description": ds_text,
                "origin": ds_origin,
                "project_description": proj_ds,
                "shared_description": shared_ds,
                "database_comment": db_ds,
            }

            proj_cols = project_columns.get(output_key, {})
            sh_cols = shared_columns.get(rkey, {})
            cm_cols = db_columns.get(rkey, {})
            # Case-insensitive lookup tables for matching SQL-selected column names to shared/DB columns.
            sh_by_key = {identifier_key(name): (name, row["description"]) for name, row in sh_cols.items()}
            cm_by_key = {identifier_key(name): (name, text) for name, text in cm_cols.items()}

            node_id, _, port = output_key.rpartition(":")
            schema_cols = known_schemas.get((node_id, port), [])
            if binding.all_passthrough:
                col_pairs: dict[str, str] = {}
                for name in [*schema_cols, *proj_cols, *sh_cols, *cm_cols]:
                    if name not in col_pairs:
                        col_pairs[name] = name
            else:
                col_pairs = dict(binding.passthrough)

            columns_resolved: dict[str, Record] = {}
            for out_col, src_col in col_pairs.items():
                proj_text = proj_cols.get(out_col, "")
                if src_col in sh_cols:
                    sh_text = sh_cols[src_col]["description"]
                else:
                    sh_text = sh_by_key.get(identifier_key(src_col), ("", ""))[1]
                if src_col in cm_cols:
                    cm_text = cm_cols[src_col]
                else:
                    cm_text = cm_by_key.get(identifier_key(src_col), ("", ""))[1]
                text, origin = _resolve_three_tier(proj_text, sh_text, cm_text)
                if text or proj_text or sh_text or cm_text:
                    columns_resolved[out_col] = {
                        "description": text,
                        "origin": origin,
                        "source_column": src_col,
                        "project_description": proj_text,
                        "shared_description": sh_text,
                        "database_comment": cm_text,
                    }

            resolved[output_key] = {
                "resource": resource_info,
                "all_passthrough": binding.all_passthrough,
                "passthrough_columns": {} if binding.all_passthrough else dict(binding.passthrough),
                "dataset": dataset_entry,
                "columns": columns_resolved,
            }
        return resolved

    def save(
        self,
        worktree: str,
        user: Record,
        *,
        connection: str,
        kind: ResourceKind,
        schema: str,
        name: str,
        entries: list[tuple[str, str, str]],
    ) -> Record:
        """Validate access and save shared descriptions for a resource from `worktree`."""
        record = self.engine.projects.get(worktree)
        project = record["project"]
        if record.get("read_only"):
            raise Problem("Job results are read-only", 403)
        if self.engine.enforce_access:
            self.engine.access.connections(project, [connection])
        conn = self.engine.store.get("connection", connection)
        if not conn:
            raise Problem("Connection not found", 404)
        definition = self.engine.catalog.connector(conn["connector"]) or {}
        expected_kind = "table" if definition.get("family") == "database" else "file"
        if kind != expected_kind:
            raise Problem("Resource kind does not match the connection family", 422)
        if kind == "table":
            if not schema.strip() or not name.strip():
                raise Problem("Specify both schema and table name", 422)
            schema_key, name_key = schema.strip(), name.strip()
        else:
            cleaned = normalize_storage_path(name)
            if not cleaned:
                raise Problem("Specify a file path under the connection", 422)
            schema_key, name_key = "", cleaned
        meta = {
            "id": conn["id"],
            "name": conn["name"],
            "description_editors": conn.get("description_editors", "editors"),
        }
        allowed, reason = self.can_edit(user, project, meta)
        if not allowed:
            if reason == "admins_only":
                raise Problem(
                    "Only instance administrators can edit shared descriptions on this connection",
                    403,
                    {"code": "shared_descriptions_admin_only", "connection": conn["name"]},
                )
            raise Problem("Your project role does not allow this action", 403)
        for target_kind, column_name, _ in entries:
            if target_kind == "column" and not column_name.strip():
                raise Problem("Specify a column name", 422)
        changed = self.engine.store.save_shared_descriptions(
            connection,
            kind,
            schema_key,
            name_key,
            entries,
            author_id=user["id"],
            author_name=user["username"],
        )
        return {
            "changed": changed,
            "shared_revision": self.engine.store.shared_descriptions_revision,
        }


def _resolve_three_tier(project: str, shared: str, database: str) -> tuple[str, Origin | None]:
    """Resolve in strict priority: 1. project, 2. shared, 3. database comment."""
    if project:
        return project, "project"
    if shared:
        return shared, "shared"
    if database:
        return database, "database"
    return "", None
