"""The editor's project snapshot with permissions and computed presentation data."""

import copy

from . import builtin_templates, variables
from .node_code import code_path
from .python_nodes import retained_contract
from .python_policy import get_policy
from .services import Services
from .templates import parse_templates, with_type_parts
from .types import Record


def project_view(services: Services, user: Record, worktree: str) -> Record:
    """The snapshot the editor polls; its nested values are shared with caches: serialize only."""
    store, projects, catalog, engine = services.store, services.projects, services.catalog, services.engine
    access = engine.access
    result = projects.snapshot(worktree, committed=True, shared=True)
    project = result["worktree"]["project"]
    result["role"] = access.role(user, project)
    # The release's code of every built-in, which a project only holds once it replaces or links it.
    result["builtin_templates"] = dict(builtin_templates.BUILTINS)
    result["python_enabled"] = get_policy(store, project)["enabled"]
    result["connections"] = []
    for c in store.connection_summaries(project):
        definition = catalog.connector(c["connector"]) or {}
        result["connections"].append(
            {
                "id": c["id"],
                "name": c["name"],
                "family": definition.get("family"),
                "capabilities": definition.get("capabilities", []),
            }
        )
    key = (worktree, result["revision"])
    derived = projects.cached(projects.views, key)
    if derived is None:
        derived = definitions(result)
        projects.cached(projects.views, key, derived)
    result.update(derived)
    result["variables"] = (
        variables.summary(
            result["bundle"],
            catalog.environment_names(),
            {
                environment: engine.pool.computed(worktree, environment, result["bundle"])
                for environment in catalog.environment_names()
            },
        )
        if result["bundle"]
        else None
    )
    result["partitions"] = {
        environment: engine.partitions.describe(
            worktree, environment, bundle=result["bundle"], revision=result["revision"]
        )
        for environment in catalog.environment_names()
    }
    return result


def definitions(result: Record) -> Record:
    """File-derived editor metadata; callers retain independent mutable copies."""
    result = copy.deepcopy(result)
    templates = (result["bundle"] or {}).get("templates", {})
    result["parsed_templates"] = parse_templates(builtin_templates.palette(templates))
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
