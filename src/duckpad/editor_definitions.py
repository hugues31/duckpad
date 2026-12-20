"""Editor metadata derived from project files: parsed templates, node code and their diagnostics."""

import copy
from collections.abc import Collection

from . import builtin_templates
from .node_code import code_path
from .python_nodes import retained_contract
from .templates import parse_templates, with_type_parts
from .types import Record


def definitions(result: Record, used: Collection[str] | None = None) -> Record:
    """File-derived editor metadata; callers retain independent mutable copies.

    `used` limits the parsed palette to these template IDs: parsing every built-in takes tens of
    milliseconds."""
    result = copy.deepcopy(result)
    templates = (result["bundle"] or {}).get("templates", {})
    palette = builtin_templates.palette(templates)
    if used is not None:
        palette = {identity: text for identity, text in palette.items() if identity in used}
    result["parsed_templates"] = parse_templates(palette)
    result["parsed_nodes"] = parse_templates((result["bundle"] or {}).get("node_sql", {}))

    for parent, graph in [
        (None, (result["bundle"] or {}).get("flow", {})),
        *((result["bundle"] or {}).get("components", {})).items(),
    ]:
        for node in graph.get("nodes", []):
            if node.get("language") == "python" and node.get("python_contract"):
                path = node.get("template") or code_path(node["id"], parent, "python")
                collection = result["parsed_templates"] if node.get("template") else result["parsed_nodes"]
                parsed = collection.get(path, {})
                sources = templates if node.get("template") else (result["bundle"] or {}).get("node_sql", {})
                retained = retained_contract(node, parsed, graph.get("edges", []), sources.get(path, ""))
                # Parameters kept from flow.json carry only their name and type.
                retained["parameters"] = [with_type_parts(p) for p in retained.get("parameters", [])]
                result["parsed_nodes"][code_path(node["id"], parent, "python")] = retained
                if retained.get("error"):
                    file = "templates/" + path if node.get("template") else path
                    located = {"node": node["id"], "code": "python_contract"}
                    message = retained["error"]
                    # A syntax error is already reported for its file: locate it on the node.
                    same = next(
                        (
                            d
                            for d in result["diagnostics"]
                            if d.get("file") == file and d.get("message") == message and "node" not in d
                        ),
                        None,
                    )
                    if same:
                        same.update(located)
                    else:
                        result["diagnostics"].append({"file": file, "message": message, **located})
    result["parsed_templates"] = {
        identity: {**parsed, "origin": builtin_templates.origin(identity, templates)}
        for identity, parsed in result["parsed_templates"].items()
    }
    return {key: result[key] for key in ("parsed_templates", "parsed_nodes", "diagnostics")}
