"""Cached column origins over saved definitions and schema metadata, without data reads."""

from collections import OrderedDict
from contextlib import suppress
from copy import deepcopy
from threading import RLock

import duckdb
import sqlglot
from sqlglot import exp

from .column_analysis import Incomplete, analyze
from .components import expand_for
from .execution.statements import compile_node, statement_kind
from .graph import connection_references, topological
from .project_schema import documentation
from .projection import generated_source
from .reshape import identifier_key
from .sql_groups import parse_query
from .templates import resource_parameters
from .trace.coverage import Coverage, OutsideCellLineage, limitation, metadata_rows
from .types import Record
from .util import Problem, digest, qi


def identity(node, port, column):
    return f"{node}/{port}/{column}"


def retained_schemas(engine, worktree, environment):
    """Columns of every retained output, keyed by (node, port)."""
    context = engine.pool.find(worktree, environment)
    if context is None:
        return {}
    with context.lock:
        return {
            (key, port): deepcopy(output.columns)
            for key, outputs in context.outputs.items()
            for port, output in outputs.items()
        }


def retained_pivots(engine, worktree, environment):
    """Only schema metadata is needed for a dynamic pivot, including one inside a CTE."""
    context = engine.pool.find(worktree, environment)
    if context is None:
        return {}
    result = {}
    with context.lock:
        for node, ports in context.outputs.items():
            for port, output in ports.items():
                if output.status != "valid":
                    continue
                stages = [
                    context.datasets[k]
                    for k in output.dependencies.values()
                    if k.startswith("set_stage_") and k in context.datasets
                ]
                pivots = [d for d in [output, *stages] if d.pivot_labels is not None]
                if len(pivots) == 1:
                    result[node, port] = {
                        "labels": pivots[0].pivot_labels,
                        "names": [c["name"] for c in pivots[0].columns],
                    }
    return result


def stale_outputs(engine, worktree, environment):
    """Retained outputs computed from other definitions than the saved ones."""
    context = engine.pool.find(worktree, environment)
    if context is None:
        return frozenset()
    with context.lock:
        return frozenset(
            (key, port)
            for key, outputs in context.outputs.items()
            for port, output in outputs.items()
            if output.status != "valid"
        )


def static_nodes(bundle, environment, computed):
    """A partition filter does not change a schema; unresolved partition expressions do."""
    nodes, edges, boundaries = expand_for(bundle, environment, computed=computed)
    for node in nodes.values():
        if node.get("partition_error") == "partition_not_calculated":
            node.pop("error", None)
    return nodes, edges, boundaries


def row_source(query, dependencies):
    """The input whose rows a query returns or aggregates, or None when no single one supplies them.

    Tables joined to it only add columns, or repeat its rows. `every` tells that each of its rows
    counts once when none of the `joined` tables, left joined, repeats it, and `aggregated` that the
    query sums them up.
    """
    ctes, every, joined, aggregated = {}, True, 0, False
    for depth in range(20):
        while isinstance(query, exp.Subquery) and not query.args.get("pivots"):
            query = query.this
        if not isinstance(query, exp.Select) or query.find(exp.Unnest, exp.Explode, exp.Lateral):
            return None
        ctes.update({identifier_key(cte.alias): cte.this for cte in query.ctes})
        sums = bool(query.args.get("group")) or any(
            not item.find_ancestor(exp.Window, exp.Subquery)
            for field in query.expressions
            for item in field.find_all(exp.AggFunc)
        )
        if depth and (sums or query.args.get("distinct")):
            # The rows are groups of those of the input.
            return None
        aggregated |= sums
        joins = query.args.get("joins") or []
        if query.args.get("distinct") or any(join.side in ("RIGHT", "FULL") for join in joins):
            return None
        joined += len(joins)
        every &= all(
            join.side == "LEFT" and not join.method and join.kind in ("", "OUTER") for join in joins
        ) and not any(
            query.args.get(clause) for clause in ("where", "having", "qualify", "limit", "offset", "sample")
        )
        source = query.args["from_"].this if query.args.get("from_") else None
        if isinstance(source, exp.Subquery):
            query = source
            continue
        if not isinstance(source, exp.Table) or source.args.get("pivots"):
            return None
        every &= not source.args.get("sample")
        if (key := identifier_key(source.name)) in ctes:
            query = ctes.pop(key)
        elif source.name in dependencies:
            node, port = dependencies[source.name]
            return {"node": node, "port": port, "every": every, "joined": joined, "aggregated": aggregated}
        else:
            return None
    return None


class ColumnLineage:
    def __init__(self, engine):
        self.engine = engine
        self.cache = OrderedDict()
        self.lock = RLock()

    def analysis(self, worktree, environment, *, snapshot=None):
        engine = self.engine
        snapshot = snapshot or engine.projects.snapshot(worktree)
        bundle = snapshot["bundle"]
        if bundle is None:
            raise Problem("Project files are invalid", 422)
        engine.catalog.environment(environment)
        schemas = retained_schemas(engine, worktree, environment)
        stale = stale_outputs(engine, worktree, environment)
        computed = engine.pool.computed(worktree, environment, bundle)
        pivots = retained_pivots(engine, worktree, environment)
        key = (
            worktree,
            environment,
            digest([bundle, sorted(schemas.items()), sorted(stale), computed, sorted(pivots.items())]),
        )
        with self.lock:
            analysis = self.cache.get(key)
            if analysis is None:
                analysis = self._build(worktree, environment, snapshot, schemas, computed, stale, pivots)
                self.cache[key] = analysis
                while len(self.cache) > 8:
                    self.cache.popitem(last=False)
            self.cache.move_to_end(key)
        return analysis

    def simulate(self, worktree, environment, snapshot, schemas, pinned=()):
        """Analyze definitions that are not saved yet. Every output that can be described
        from its code is; the others, and the `pinned` ones, keep the columns of `schemas`."""
        computed = self.engine.pool.computed(worktree, environment, snapshot["bundle"])
        stale = frozenset(schemas) - frozenset(pinned)
        return self._build(worktree, environment, snapshot, schemas, computed, stale)

    def describe(self, worktree, environment, node, port=None, column=None, *, snapshot=None):
        outputs, steps, boundaries = self.analysis(worktree, environment, snapshot=snapshot)
        if node in boundaries:
            ports = boundaries[node]["outputs"]
            chosen = {
                name: outputs.get(tuple(target)) for name, target in ports.items() if not port or name == port
            }
        else:
            chosen = {
                name: value
                for (key, name), value in outputs.items()
                if key == node and (not port or name == port)
            }
        written: dict[str, dict] = {}
        if not chosen:
            # A node without output, an export, writes what it reads: like its results,
            # its columns are those of each input, carried as they are.
            for name, target in self._inputs(worktree, environment, node, snapshot).items():
                upstream = outputs.get(target)
                if upstream is None or (port and name != port):
                    continue
                columns = []
                for item in upstream["columns"]:
                    read = steps[item["id"]]
                    id_ = identity(node, name, item["name"])
                    written[id_] = {
                        **read,
                        "id": id_,
                        "node": node,
                        "port": name,
                        "kind": "carried",
                        "expression": None,
                        "inputs": [{k: read[k] for k in ("id", "node", "port", "column")}],
                        "selection": [],
                        "tables": [{"node": target[0], "port": target[1]}],
                        "description": "",
                        "resource": {},
                    }
                    columns.append({**item, "id": id_, "kind": "carried"})
                chosen[name] = {**upstream, "columns": columns}
        if not chosen:
            raise Problem("Node or output not found", 404)
        result = {
            "node": node,
            "outputs": [
                {"port": name, **{key: item for key, item in value.items() if key != "rows"}}
                for name, value in chosen.items()
                if value
            ],
        }
        if column is None:
            return deepcopy(result)
        if not port and len(chosen) != 1:
            raise Problem("Choose an output for this column", 422)
        output = next(iter(chosen.values()))
        root = next((c["id"] for c in output["columns"] if c["name"] == column), None)
        if root is None:
            if output["status"] != "complete":
                return {
                    **result,
                    "root": None,
                    "steps": [],
                    "complete": False,
                    **limitation(output["coverage_category"]),
                }
            raise Problem("Column not found", 404)
        selected = {}

        def visit(key):
            step = written.get(key) or steps.get(key)
            if key in selected or step is None:
                return
            selected[key] = step
            for ref in step["inputs"]:
                visit(ref["id"])

        visit(root)
        missing = next((s for s in selected.values() if s["status"] != "complete"), None)
        resolved_steps = deepcopy(list(selected.values()))
        effective_snapshot = snapshot or self.engine.projects.snapshot(worktree)
        try:
            resolved_sources = self.engine.shared_descriptions.resolve_worktree(
                worktree, environment, effective_snapshot
            )
        except Problem:
            resolved_sources = {}
        if resolved_sources:
            for step in resolved_steps:
                if step.get("description"):
                    continue
                entry = (
                    resolved_sources.get(f"{step['node']}:{step['port']}", {})
                    .get("columns", {})
                    .get(step["column"])
                )
                if entry and entry.get("description"):
                    step["description"] = entry["description"]
        return deepcopy(
            {
                **result,
                "root": root,
                "steps": resolved_steps,
                "complete": missing is None,
                **(limitation(missing["coverage_category"]) if missing else {}),
            }
        )

    def _inputs(self, worktree, environment, node, snapshot=None):
        """The upstream output read by each input of a node which has no output of its own."""
        bundle = (snapshot or self.engine.projects.snapshot(worktree))["bundle"]
        computed = self.engine.pool.computed(worktree, environment, bundle)
        nodes, edges, _ = static_nodes(bundle, environment, computed)
        if node not in nodes or nodes[node]["parsed"]["outputs"]:
            return {}
        return {e["target_handle"]: (e["source"], e["source_handle"]) for e in edges if e["target"] == node}

    def _build(self, worktree, environment, snapshot, schemas, computed, stale=frozenset(), pivots=None):
        engine = self.engine
        bundle = snapshot["bundle"]
        nodes, edges, boundaries = static_nodes(bundle, environment, computed)
        project = snapshot["worktree"]["project"]
        files = engine.store.paths.project_files(project, worktree, environment)
        outputs, steps, relations = {}, {}, {}
        # An isolated empty database can describe literal queries and typed empty inputs.
        # It cannot open files, attach connections, install extensions or read any project rows.
        with duckdb.connect(
            config={
                "enable_external_access": False,
                "autoload_known_extensions": False,
                "autoinstall_known_extensions": False,
                "threads": 1,
            }
        ) as db:
            for index, key in enumerate(topological(nodes, edges, tolerant=True)):
                node = nodes[key]
                incoming = [e for e in edges if e["target"] == key]
                inputs = {
                    e["target_handle"]: qi(relations[(e["source"], e["source_handle"])])
                    for e in incoming
                    if (e["source"], e["source_handle"]) in relations
                }
                names = {port: f"relation_{index}_{i}" for i, port in enumerate(node["parsed"]["outputs"])}
                relations.update({(key, port): name for port, name in names.items()})
                dependencies = {
                    relations[(e["source"], e["source_handle"])]: (e["source"], e["source_handle"])
                    for e in incoming
                    if (e["source"], e["source_handle"]) in relations
                }
                columns = {
                    e["target_handle"]: outputs.get((e["source"], e["source_handle"]), {}).get("columns", [])
                    for e in incoming
                }
                statements = {}
                reason = "python" if node.get("language") == "python" else "incomplete"
                if not node.get("error") and reason != "python":
                    try:
                        captured, _ = engine.pool.connections.capture(
                            worktree, connection_references(node), environment
                        )
                        statements = {
                            s["output"]: s
                            for s in compile_node(node, inputs, names, captured, files, columns)
                            if statement_kind(s) == "output"
                        }
                    except (Problem, sqlglot.errors.SqlglotError, KeyError):
                        pass
                for port, relation in names.items():
                    statement = statements.get(port)
                    known = schemas.get((key, port))
                    analyzed, rows = None, None
                    source = False
                    status = reason
                    missing = list(
                        dict.fromkeys(
                            n
                            for target in dependencies.values()
                            for n in outputs.get(target, {}).get("run_nodes", [])
                        )
                    )
                    schema = {
                        name: {c["name"]: c["type"] or "UNKNOWN" for c in outputs[target]["columns"]}
                        for name, target in dependencies.items()
                        if target in outputs and outputs[target]["columns"]
                    }
                    if statement:
                        query = parse_query(statement["sql"])
                        if not isinstance(query, (exp.Query, exp.Pivot)):
                            raise Problem("An output must be a query", 422)
                        # A block reading an earlier output remains a link, even on a source node.
                        reads = [t for t in query.find_all(exp.Table) if t.name in dependencies]
                        source = bool(statement["source"] and not reads and not generated_source(query))
                        rows = row_source(query, dependencies)
                        native = known if (key, port) not in stale else None
                        describe_failed = False
                        # Columns retained from other definitions describe an older query: the
                        # saved code is the reference whenever DuckDB can describe it.
                        if known is None or (key, port) in stale:
                            try:
                                described = db.execute(
                                    "DESCRIBE " + statement["sql"], statement["bindings"]
                                ).fetchall()
                                # Duplicate names are renamed when stored: only a run knows them.
                                if len({identifier_key(c[0]) for c in described}) == len(described):
                                    native = known = [{"name": c[0], "type": c[1]} for c in described]
                            except duckdb.Error:
                                describe_failed = True
                        try:
                            labels = {
                                relations[(e["source"], e["source_handle"])]: e["target_handle"]
                                for e in incoming
                                if (e["source"], e["source_handle"]) in relations
                            }
                            labels.update({value: name for name, value in names.items()})
                            analyzed = (
                                analyze(
                                    statement["sql"],
                                    schema,
                                    labels,
                                    statement["bindings"],
                                    output_names=[c["name"] for c in native] if native else None,
                                    pivot_schema=(pivots or {}).get((key, port)),
                                )
                                if not source
                                else None
                            )
                            status = "complete"
                        except Incomplete as error:
                            status = "incomplete"
                            if error.args == ("dynamic_pivot_schema",):
                                status = "needs_run"
                                missing = missing or [key]
                        except (sqlglot.errors.SqlglotError, KeyError, IndexError):
                            status = "incomplete"
                        if describe_failed and known is None:
                            # Explicit output names are still useful without a type. Stars
                            # with unknown schemas must name the node to run instead.
                            selected = (
                                [a["name"] for a in analyzed]
                                if analyzed
                                else getattr(query, "named_selects", [])
                            )
                            if selected and "*" not in selected:
                                known = [{"name": name, "type": ""} for name in selected]
                    if not known:
                        known = []
                        status = "python" if reason == "python" else "needs_run"
                        missing = missing or [key]
                    elif analyzed is not None and [identifier_key(c["name"]) for c in known] != [
                        identifier_key(a["name"]) for a in analyzed
                    ]:
                        # Retained columns may belong to an older definition. Never align by position.
                        analyzed = None
                        status = "incomplete"
                    outside = status in {"needs_run", "python"} or (statement and metadata_rows(query))
                    category = OutsideCellLineage.category if outside else Coverage.category
                    descriptions = documentation(bundle, "columns").get(f"{key}:{port}", {})
                    entries = []

                    def reference(ref, dependencies=dependencies):
                        target, output = dependencies[ref[0]]
                        return {
                            "id": identity(target, output, ref[1]),
                            "node": target,
                            "port": output,
                            "column": ref[1],
                        }

                    for ordinal, col in enumerate(known):
                        id_ = identity(key, port, col["name"])
                        # The complete name sequence was checked against the native schema above.
                        analysis = analyzed[ordinal] if analyzed else None
                        refs = [reference(ref) for ref in analysis["refs"]] if analysis else []
                        kind = (
                            "source"
                            if source
                            else "carried"
                            if analysis and analysis["passthrough"]
                            else "computed"
                        )
                        item: Record = {
                            "id": id_,
                            "node": key,
                            "port": port,
                            "column": col["name"],
                            "type": col["type"],
                            "kind": kind,
                            "status": status,
                            **(limitation(category) if status != "complete" else {}),
                            "expression": analysis["expression"] if analysis else None,
                            "inputs": refs,
                            "selection": [
                                {**s, "inputs": [reference(ref) for ref in s["refs"]]}
                                for s in analysis["selection"]
                            ]
                            if analysis
                            else [],
                            "tables": [{"node": e["source"], "port": e["source_handle"]} for e in incoming],
                            "description": descriptions.get(col["name"], ""),
                            "resource": resource_parameters(node["parsed"], node.get("params", {}))
                            if source
                            else {},
                            "run_nodes": missing,
                        }
                        for condition in item["selection"]:
                            condition.pop("refs")
                        steps[id_] = item
                        origin = item
                        visited = set()
                        while (
                            origin["kind"] == "carried"
                            and len(origin["inputs"]) == 1
                            and origin["id"] not in visited
                        ):
                            visited.add(origin["id"])
                            origin = steps.get(origin["inputs"][0]["id"], origin)
                        entries.append(
                            {
                                **col,
                                "id": id_,
                                "kind": kind,
                                "status": status,
                                "origin": {
                                    k: origin[k] for k in ("node", "port", "column", "kind", "status")
                                },
                            }
                        )
                    outputs[(key, port)] = {
                        "columns": entries,
                        "status": status,
                        **(limitation(category) if status != "complete" else {}),
                        "run_nodes": missing,
                        "tables": [{"node": e["source"], "port": e["source_handle"]} for e in incoming]
                        if reason == "python"
                        else [],
                        "rows": rows,
                    }
                    if known and all(c["type"] for c in known):
                        with suppress(duckdb.Error):
                            db.execute(
                                f"CREATE TABLE {qi(relation)} ("
                                + ", ".join(f"{qi(c['name'])} {c['type']}" for c in known)
                                + ")"
                            )
                    dependencies[relation] = (key, port)
        return outputs, steps, boundaries
