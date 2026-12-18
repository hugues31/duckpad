"""Resolve authored column descriptions through unchanged SQL projections and component ports."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .components import component_paths
from .types import Record
from .util import Problem

if TYPE_CHECKING:
    from .engine import Engine


def inherited_columns(engine: Engine, worktree: str, environment: str, snapshot: Record) -> Record:
    """Map each inherited definition to the column where its nearest override was written."""
    bundle = snapshot["bundle"]
    authored = (bundle or {}).get("documentation", {}).get("columns", {})
    if not any(authored.values()):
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
            if authored.get(f"{node}:{port}", {}).get(column):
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


def described_columns(engine: Engine, worktree: str, environment: str, snapshot: Record) -> Record:
    """Output -> column -> its definition as readers see it, with the origin of an inherited one."""
    authored = (snapshot["bundle"] or {}).get("documentation", {}).get("columns", {})
    try:
        inherited = inherited_columns(engine, worktree, environment, snapshot)
    except Problem:
        # Definitions that cannot be analyzed still have the descriptions written on them.
        inherited = {}
    result: Record = {}
    for output in authored.keys() | inherited.keys():
        for column in authored.get(output, {}).keys() | inherited.get(output, {}).keys():
            origin = inherited.get(output, {}).get(column)
            text = (
                authored[f"{origin['node']}:{origin['port']}"][origin["column"]]
                if origin
                else authored[output][column]
            )
            if text:
                result.setdefault(output, {})[column] = {
                    "description": text,
                    **({"inherited_from": origin} if origin else {}),
                }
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
