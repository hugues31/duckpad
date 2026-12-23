"""Resolve authored, shared and database descriptions, and carry them through unchanged SQL projections."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .components import component_paths
from .project_schema import documentation
from .types import Record
from .util import Problem

if TYPE_CHECKING:
    from .engine import Engine


def _resource_label(resource: Record) -> str:
    if resource["kind"] == "table" and resource.get("schema"):
        return f"{resource['schema']}.{resource['name']}"
    return resource["name"]


def _defined_columns(bundle: Record, resolved_sources: dict[str, Record]) -> dict[str, dict[str, Record]]:
    """Map `output -> column -> {description, origin, resource?}` for every directly described column."""
    authored = documentation(bundle, "columns")
    defined: dict[str, dict[str, Record]] = {}
    for output, columns in authored.items():
        for name, text in columns.items():
            if text:
                defined.setdefault(output, {})[name] = {"description": text, "origin": "project"}
    for output, entry in resolved_sources.items():
        resource = entry["resource"]
        for name, column in entry.get("columns", {}).items():
            if column.get("description"):
                defined.setdefault(output, {})[name] = {
                    "description": column["description"],
                    "origin": column["origin"],
                    "resource": resource,
                }
    return defined


def inherited_columns(
    engine: Engine,
    worktree: str,
    environment: str,
    snapshot: Record,
    *,
    resolved_sources: dict[str, Record] | None = None,
) -> Record:
    """Map each inherited definition to the column where its nearest effective definition sits."""
    bundle = snapshot["bundle"]
    if resolved_sources is None:
        resolved_sources = engine.shared_descriptions.resolve_worktree(worktree, environment, snapshot)
    defined = _defined_columns(bundle, resolved_sources)
    if not any(defined.values()):
        return {}
    outputs, steps, boundaries = engine.column_lineage.analysis(worktree, environment, snapshot=snapshot)
    parents = {}
    # SQL lineage refers to the producing leaf. Preserve the exposed port a reader actually
    # connected, since that component instance can document its output in its own terms.
    connected = defaultdict(set)
    graphs = {"": bundle["flow"]}
    for component, prefixes in component_paths(bundle).items():
        graphs.update((prefix, bundle["components"][component]) for prefix in prefixes)
    for prefix, graph in graphs.items():
        for edge in graph.get("edges", []):
            source = (prefix + edge["source"], edge["source_handle"])
            target = (prefix + edge["target"], edge["target_handle"])
            leaf = boundaries.get(source[0], {}).get("outputs", {}).get(source[1], source)
            consumer = boundaries.get(target[0], {}).get("inputs", {}).get(target[1], target)
            connected[consumer[0], *leaf].add(source)
        instance = prefix.removesuffix("::")
        for port, leaf in boundaries.get(instance, {}).get("outputs", {}).items():
            inner = graph.get("outputs", {}).get(port)
            if inner and leaf != (instance, port):
                for col in outputs.get(tuple(leaf), {}).get("columns", []):
                    parents[instance, port, col["name"]] = (
                        prefix + inner["node"],
                        inner["port"],
                        col["name"],
                    )

    for step in steps.values():
        if (
            step["kind"] != "carried"
            or step["status"] != "complete"
            or step["run_nodes"]
            or len(step["inputs"]) != 1
        ):
            continue
        ref = step["inputs"][0]
        source = (ref["node"], ref["port"])
        ports = connected.get((step["node"], *source), {source})
        # Distinct exposed ports can share a physical leaf but carry different definitions.
        if len(ports) == 1:
            parents[step["node"], step["port"], step["column"]] = (*next(iter(ports)), ref["column"])

    origins = {}
    result: Record = {}
    for key in parents:
        path = []
        current = key
        while current not in origins:
            node, port, column = current
            if defined.get(f"{node}:{port}", {}).get(column):
                origins[current] = current
                break
            if current not in parents:
                origins[current] = None
                break
            # A cycle in an incomplete graph has no provable origin.
            origins[current] = None
            path.append(current)
            current = parents[current]
        origin = origins[current]
        for child in path:
            origins[child] = origin
        if origin and origin != key:
            node, port, column = key
            result.setdefault(f"{node}:{port}", {})[column] = {
                "node": origin[0],
                "port": origin[1],
                "column": origin[2],
            }
    return result


def resolved_documentation(
    engine: Engine,
    worktree: str,
    environment: str,
    snapshot: Record,
    *,
    user: Record | None = None,
    include_readers: bool = False,
) -> Record:
    """Full resolved documentation payload for the editor and Documentation tab."""
    bundle = snapshot.get("bundle")
    if not bundle:
        return {
            "revision": snapshot["revision"],
            "shared_revision": engine.store.shared_descriptions_revision,
            "outputs": {},
            "inherited": {},
        }
    outputs = engine.shared_descriptions.resolve_worktree(
        worktree, environment, snapshot, user=user, include_readers=include_readers
    )
    defined = _defined_columns(bundle, outputs)
    try:
        inherited = inherited_columns(engine, worktree, environment, snapshot, resolved_sources=outputs)
    except Problem:
        inherited = {}
    enriched_inherited: Record = {}
    for output_key, cols in inherited.items():
        for column_name, origin in cols.items():
            entry = defined.get(f"{origin['node']}:{origin['port']}", {}).get(origin["column"])
            if not entry:
                continue
            enriched_inherited.setdefault(output_key, {})[column_name] = {
                **origin,
                "description": entry["description"],
                "origin": entry["origin"],
            }
    return {
        "revision": snapshot["revision"],
        "shared_revision": engine.store.shared_descriptions_revision,
        "outputs": outputs,
        "inherited": enriched_inherited,
    }


def resolve_sources(engine: Engine, worktree: str, environment: str, snapshot: Record) -> dict[str, Record]:
    """Resolve connection-backed source descriptions, falling back to empty on errors."""
    try:
        return engine.shared_descriptions.resolve_worktree(worktree, environment, snapshot)
    except Problem:
        return {}


def described_datasets(
    engine: Engine,
    worktree: str,
    environment: str,
    snapshot: Record,
    *,
    resolved_sources: dict[str, Record] | None = None,
) -> Record:
    """Output -> its resolved dataset description, plus shared/database provenance when applicable."""
    bundle = snapshot.get("bundle") or {}
    authored = documentation(bundle, "datasets")
    if resolved_sources is None:
        resolved_sources = resolve_sources(engine, worktree, environment, snapshot)
    result: Record = {}
    for output, text in authored.items():
        if text:
            result[output] = {"description": text}
    for output, entry in resolved_sources.items():
        dataset = entry["dataset"]
        text = dataset.get("description", "")
        if not text:
            continue
        item: Record = {"description": text}
        if dataset["origin"] in ("shared", "database"):
            item["source"] = dataset["origin"]
            item["connection"] = entry["resource"]["connection"]
            item["resource"] = _resource_label(entry["resource"])
        result[output] = item
    return result


def described_columns(
    engine: Engine,
    worktree: str,
    environment: str,
    snapshot: Record,
    *,
    resolved_sources: dict[str, Record] | None = None,
) -> Record:
    """Output -> column -> its definition as readers see it, with inheritance or shared provenance."""
    bundle = snapshot["bundle"]
    if resolved_sources is None:
        resolved_sources = resolve_sources(engine, worktree, environment, snapshot)
    defined = _defined_columns(bundle, resolved_sources)
    try:
        inherited = inherited_columns(
            engine, worktree, environment, snapshot, resolved_sources=resolved_sources
        )
    except Problem:
        # Definitions that cannot be analyzed still have the descriptions written or shared on them.
        inherited = {}
    result: Record = {}
    for output in defined.keys() | inherited.keys():
        for column in defined.get(output, {}).keys() | inherited.get(output, {}).keys():
            origin = inherited.get(output, {}).get(column)
            if origin:
                source_entry = defined.get(f"{origin['node']}:{origin['port']}", {}).get(origin["column"])
                text = source_entry["description"] if source_entry else ""
                if text:
                    result.setdefault(output, {})[column] = {
                        "description": text,
                        "inherited_from": origin,
                    }
            else:
                direct = defined[output][column]
                text = direct["description"]
                if text:
                    item: Record = {"description": text}
                    if direct["origin"] in ("shared", "database") and direct.get("resource"):
                        item["source"] = direct["origin"]
                        item["connection"] = direct["resource"]["connection"]
                        item["resource"] = _resource_label(direct["resource"])
                    result.setdefault(output, {})[column] = item
    return result


def column_types(engine: Engine, worktree: str, environment: str, snapshot: Record) -> Record:
    """Output -> column -> type, as far as saved code and retained schemas tell without a run."""
    outputs, _, boundaries = engine.column_lineage.analysis(worktree, environment, snapshot=snapshot)
    types = {
        f"{node}:{port}": {column["name"]: column["type"] for column in output["columns"]}
        for (node, port), output in outputs.items()
    }
    for instance, boundary in boundaries.items():
        for port, leaf in boundary["outputs"].items():
            types.setdefault(f"{instance}:{port}", types.get(f"{leaf[0]}:{leaf[1]}", {}))
    return types
