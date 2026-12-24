"""Project-owned reusable subgraphs with stable boundary ports."""

import copy
import tomllib
from typing import Any

from . import (
    named_documents,
    partitions,
    project_files,
    project_schema,
    semantics,
    value_sources,
    variables,
)
from .graph import output_ports
from .muting import passthrough
from .node_code import code_path, node_sql
from .node_names import name_text, node_caption
from .python_environment import requirement_name
from .python_nodes import retained_contract
from .templates import IDENTIFIER, directives, parse_template
from .util import Problem, uid

DOCUMENTATION_SECTIONS = ("nodes", "datasets", "columns")


def in_subtree(key, root):
    """Whether an expanded node key is the root node or nested inside that component instance."""
    return key == root or key.startswith(root + "::")


def missing_node(nodes, key):
    """The error for a node absent from the expanded flow, such as one inside a muted component instance."""
    muted = next((n for n in nodes if key.startswith(n + "::") and nodes[n].get("muted")), None)
    if muted:
        return Problem(f"Unmute {nodes[muted]['display_name']} to use the nodes it contains", 422)
    return Problem("Node not found", 404)


def expand_for(bundle, environment, tolerant=True, computed=None, partition=None):
    """Expand a bundle with variable references bound to their values in an environment."""
    nodes, edges, boundaries = expand(bundle, tolerant=tolerant)
    partitions.plan(bundle, nodes, edges, boundaries)
    variables.bind(bundle, nodes, environment, computed)
    partitions.bind(nodes, partition)
    return nodes, edges, boundaries


def expand(bundle, tolerant=False):
    nodes, edges, boundaries = {}, [], {}

    def add_leaf(node, key, path, template, text, local_ports, error=None):
        nodes[key] = {
            **copy.deepcopy(node),
            "id": key,
            "root": key.split("::")[0],
            "display_name": name_text(path),
            "parsed": template,
            "template_sql": text,
            **({"error": error} if error else {}),
        }
        local_ports[node["id"]] = {
            direction: {port: (key, port) for port in template[direction]}
            for direction in ("inputs", "outputs")
        }

    def visit(graph, prefix="", stack=(), parents=()):
        local_ports = {}
        for node in graph.get("nodes", []):
            key = prefix + node["id"]
            # Display name parts: component instances, then this node.
            path = [*parents, node_caption(bundle, node, stack[-1] if stack else None)]
            try:
                if node.get("muted"):
                    template, text, aliases = passthrough(bundle, node, stack[-1] if stack else None)
                    add_leaf(
                        {**node, "language": "sql", "params": {}, "mute_inputs": aliases},
                        key,
                        path,
                        template,
                        text,
                        local_ports,
                    )
                    if node.get("component"):
                        boundaries[key] = local_ports[node["id"]]
                    # Keep the original sockets for resolving edges, but only routed inputs are required.
                    template["inputs"] = list(aliases.values())
                    continue
                if node.get("component"):
                    definition_id = node["component"]
                    if definition_id in stack:
                        raise Problem("Recursive component reference: " + " → ".join((*stack, definition_id)))
                    if definition_id not in bundle["components"]:
                        raise Problem(f"Missing component: {definition_id}")
                    definition = copy.deepcopy(bundle["components"][definition_id])
                    for name, parameter in definition.get("parameters", {}).items():
                        value = node.get("params", {}).get(name, parameter.get("default"))
                        for target in parameter.get("targets", []):
                            target_node = next(
                                (n for n in definition.get("nodes", []) if n["id"] == target["node"]), None
                            )
                            if not target_node:
                                raise Problem(f"Invalid exposed parameter target: {name}")
                            target_node.setdefault("params", {})[target["param"]] = value
                    inner = visit(definition, key + "::", (*stack, definition_id), path)
                    ports = {"inputs": {}, "outputs": {}}
                    for direction in ("inputs", "outputs"):
                        for name, target in definition.get(direction, {}).items():
                            try:
                                ports[direction][name] = inner[target["node"]][direction][target["port"]]
                            except KeyError as error:
                                raise Problem(
                                    f"Invalid component {definition_id} {direction} port: {name}"
                                ) from error
                    local_ports[node["id"]] = ports
                    boundaries[key] = ports
                else:
                    text = node_sql(bundle, node, stack[-1] if stack else None)
                    if node.get("language") == "python":
                        try:
                            template = parse_template(text, "python")
                        except Problem as error:
                            # An invalid edit keeps the last valid ports, so the rest of the
                            # flow is still validated and the error is reported once, in place.
                            if not node.get("python_contract"):
                                raise
                            template = {"error": str(error)}
                        template = retained_contract(node, template, graph.get("edges", []), text)
                        if template.get("error"):
                            add_leaf(node, key, path, template, text, local_ports, template["error"])
                            continue
                    else:
                        template = parse_template(text, node.get("language", "sql"))
                    add_leaf(node, key, path, template, text, local_ports)
            except Problem as error:
                if not tolerant:
                    raise
                for old in list(nodes):
                    if in_subtree(old, key):
                        del nodes[old]
                edges[:] = [
                    e
                    for e in edges
                    if not (e["source"].startswith(key + "::") or e["target"].startswith(key + "::"))
                ]
                try:
                    text = node_sql(bundle, node, stack[-1] if stack else None)
                except Problem:
                    text = ""
                declared = directives(text)
                inputs = {port for kind, port in declared if kind == "input" and IDENTIFIER.fullmatch(port)}
                outputs = {port for kind, port in declared if kind == "output" and IDENTIFIER.fullmatch(port)}
                inputs.update(e["target_handle"] for e in graph.get("edges", []) if e["target"] == node["id"])
                outputs.update(
                    e["source_handle"] for e in graph.get("edges", []) if e["source"] == node["id"]
                )
                for direction, ports in (("inputs", inputs), ("outputs", outputs)):
                    ports.update(
                        p["port"] for p in graph.get(direction, {}).values() if p["node"] == node["id"]
                    )
                # Keep the node and its known ports so its error is shown in place.
                template = {
                    "writes_external": False,
                    "inputs": sorted(inputs),
                    "outputs": sorted(outputs),
                    "parameters": [],
                }
                if node.get("language") == "python" and node.get("python_contract"):
                    template = retained_contract(node, {"error": str(error)}, graph.get("edges", []), text)
                add_leaf(node, key, path, template, text, local_ports, str(error))
        for edge in graph.get("edges", []):
            try:
                source, output = local_ports[edge["source"]]["outputs"][edge["source_handle"]]
                target, input_name = local_ports[edge["target"]]["inputs"][edge["target_handle"]]
            except KeyError as error:
                message = f"Invalid edge or incompatible interface: {edge.get('id', 'unknown')}"
                if not tolerant:
                    raise Problem(message) from error
                target_key = prefix + edge["target"]
                for key, node in nodes.items():
                    if in_subtree(key, target_key):
                        node["error"] = message
                continue
            edges.append(
                {
                    "id": prefix + edge["id"],
                    "source": source,
                    "source_handle": output,
                    "target": target,
                    "target_handle": input_name,
                }
            )
        return local_ports

    visit(bundle["flow"])
    edges = [
        edge
        for edge in edges
        if not nodes[edge["target"]].get("muted")
        or edge["target_handle"] in nodes[edge["target"]]["parsed"]["inputs"]
    ]
    if tolerant:
        occupied = set()
        for edge in edges:
            port = (edge["target"], edge["target_handle"])
            if port in occupied:
                nodes[edge["target"]]["error"] = (
                    f"Input {nodes[edge['target']]['display_name']}.{port[1]} has more than one source"
                )
            occupied.add(port)
        for key, node in nodes.items():
            for port in node["parsed"]["inputs"]:
                if (key, port) not in occupied:
                    node["error"] = f"Connect input {port} on {node['display_name']}"
    return nodes, edges, boundaries


def output_port(bundle, node, output):
    """The `(producer, port)` behind a node's output, through component instance boundaries."""
    nodes, _, boundaries = expand(bundle, tolerant=True)
    ports = output_ports(nodes, boundaries, node)
    if output not in ports:
        raise Problem("Output port not found", 404)
    return ports[output]


def group(bundle, selection, label, exposed=None, parent=None):
    bundle = copy.deepcopy(bundle)
    if parent and parent not in bundle["components"]:
        raise Problem(f"Missing component: {parent}", 404)
    graph = bundle["components"][parent] if parent else bundle["flow"]
    selected = set(selection)
    internal = [n for n in graph["nodes"] if n["id"] in selected]
    if not internal:
        raise Problem("Select at least one node")
    collector = next((n["partitions"] for n in internal if "partitions" in n), None)
    if collector is not None and (len(internal) > 1 or parent):
        raise Problem(
            "Grouping would hide an all-partitions boundary; keep its collector outside the component"
        )
    component_id, instance_id = uid("component_"), uid("node_")
    definition: dict[str, Any] = {
        "id": component_id,
        "name": label,
        "description": "",
        "nodes": internal,
        "edges": [],
        "inputs": {},
        "outputs": {},
        "parameters": exposed or {},
    }
    prefixes = component_paths(bundle).get(parent, []) if parent else [""]
    for section in DOCUMENTATION_SECTIONS:
        values = bundle.get("documentation", {}).get(section)
        if not isinstance(values, dict):
            continue  # documentation_problems reports it; nothing to carry.
        for prefix in prefixes:
            for key in list(values):
                local = key[len(prefix) :] if key.startswith(prefix) else ""
                if any(local == node or local.startswith(node + ":") for node in selected):
                    value = values.pop(key)
                    values[prefix + instance_id + "::" + local] = value
                    definition.setdefault("documentation", {}).setdefault(section, {})[local] = copy.deepcopy(
                        value
                    )
    # Named documents such as views follow their nodes into the instance, or the next save would prune them.
    for spec in project_files.NAMED:
        named_documents.regroup(bundle.get(spec.section), prefixes, instance_id, selected)
    outer = []
    outgoing_ports, incoming_ports = {}, {}
    for edge in graph["edges"]:
        a, b = edge["source"] in selected, edge["target"] in selected
        if a and b:
            definition["edges"].append(edge)
        elif b:
            key = (edge["target"], edge["target_handle"])
            port = incoming_ports.setdefault(key, f"input_{len(incoming_ports) + 1}")
            definition["inputs"][port] = {"node": key[0], "port": key[1]}
            outer.append({**edge, "target": instance_id, "target_handle": port})
        elif a:
            key = (edge["source"], edge["source_handle"])
            port = outgoing_ports.setdefault(key, f"output_{len(outgoing_ports) + 1}")
            definition["outputs"][port] = {"node": key[0], "port": key[1]}
            outer.append({**edge, "source": instance_id, "source_handle": port})
        else:
            outer.append(edge)
    # Preserve the containing component's boundary and exposed parameters.
    for direction, lookup in (("inputs", incoming_ports), ("outputs", outgoing_ports)):
        for name, target in graph.get(direction, {}).items():
            if target["node"] in selected:
                key = (target["node"], target["port"])
                port = lookup.setdefault(key, f"{direction[:-1]}_{len(lookup) + 1}")
                definition[direction][port] = dict(target)
                graph[direction][name] = {"node": instance_id, "port": port}
    for name, parameter in graph.get("parameters", {}).items():
        targets = []
        for target in parameter.get("targets", []):
            if target["node"] in selected:
                exposed_name = f"{name}_{len(definition['parameters']) + 1}"
                definition["parameters"][exposed_name] = {**copy.deepcopy(parameter), "targets": [target]}
                targets.append({"node": instance_id, "param": exposed_name})
            else:
                targets.append(target)
        parameter["targets"] = targets
    instance_params = expose_variables(bundle, internal, definition["parameters"], parent)
    # Expose unconnected terminal outputs too, so a grouped result is inspectable.
    for node in internal:
        outputs = (
            bundle["components"][node["component"]].get("outputs", {})
            if node.get("component")
            else parse_template(node_sql(bundle, node, parent), node.get("language", "sql"))["outputs"]
        )
        for output in outputs:
            key = (node["id"], output)
            if key not in outgoing_ports and not any(
                e["source"] == key[0] and e["source_handle"] == key[1] for e in definition["edges"]
            ):
                port = f"output_{len(definition['outputs']) + 1}"
                definition["outputs"][port] = {"node": key[0], "port": key[1]}
    if not parent:
        nodes, _, boundaries = expand(bundle, tolerant=True)
        for name, source in value_sources.sources(bundle, nodes, boundaries).items():
            origin = source["from"]
            if "error" in source or origin["node"] not in selected:
                continue
            target = {"node": origin["node"], "port": origin["port"]}
            port = next((p for p, output in definition["outputs"].items() if output == target), None)
            if port is None:
                port = f"output_{len(definition['outputs']) + 1}"
                definition["outputs"][port] = target
            bundle["variables"][name]["from"] = {
                "node": instance_id,
                "port": port,
                "column": origin["column"],
            }
    instance_outputs = {}
    if not parent:
        for node in internal:
            for output, metadata in node.pop("outputs", {}).items():
                target = {"node": node["id"], "port": output}
                port = next((p for p, o in definition["outputs"].items() if o == target), None)
                if port is None:
                    port = f"output_{len(definition['outputs']) + 1}"
                    definition["outputs"][port] = target
                instance_outputs[port] = metadata
        dimension = partitions.definition(bundle["flow"])
        if dimension and dimension["values"].get("node") in selected:
            nodes, _, boundaries = expand(bundle, tolerant=True)
            source = value_sources.locate(bundle, nodes, boundaries, dimension["values"])
            target = {"node": source["from"]["node"], "port": source["from"]["port"]}
            port = next((p for p, o in definition["outputs"].items() if o == target), None)
            if port is None:
                port = f"output_{len(definition['outputs']) + 1}"
                definition["outputs"][port] = target
            bundle["flow"]["partitions"][dimension["name"]]["values"] = {
                "node": instance_id,
                "port": port,
                "column": source["from"]["column"],
            }
    for node in internal:
        node.pop("partitions", None)
        if not node.get("template") and not node.get("component"):
            code = bundle.setdefault("node_sql", {})
            code[code_path(node["id"], component_id, node.get("language", "sql"))] = code.pop(
                code_path(node["id"], parent, node.get("language", "sql"))
            )
    bundle["components"][component_id] = definition
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in selected] + [
        {
            "id": instance_id,
            "component": component_id,
            "label": label,
            "params": instance_params,
            **({"outputs": instance_outputs} if instance_outputs else {}),
            **({"partitions": collector} if collector is not None else {}),
            "position": internal[0].get("position", {"x": 100, "y": 100}),
        }
    ]
    graph["edges"] = outer
    expand(bundle)
    return bundle, instance_id


def expose_variables(bundle, internal, exposed, parent=None):
    """Move variable bindings and references of grouped nodes to exposed parameters of the new instance.

    Definitions never reference variables, so each bound parameter, and each expression that
    references variables, becomes an exposed parameter, or reuses one already targeting it. The
    instance binds it to the same variable or holds the same expression.
    """
    instance_params = {}
    for node in internal:
        params = node.get("params")
        using = variables.references(params).keys() | variables.referenced(params).keys()
        using |= {p for p, v in (params or {}).items() if partitions.references(v)}
        for param in [param for param in (params or {}) if param in using]:
            target = {"node": node["id"], "param": param}
            key = next(
                (k for k, p in exposed.items() if isinstance(p, dict) and target in p.get("targets", [])),
                None,
            )
            if key is None:
                key = param
                suffix = 2
                while key in exposed:
                    key, suffix = f"{param}_{suffix}", suffix + 1
                exposed[key] = {"targets": [target]}
                parameter_type = parameter_types(bundle, node, parent).get(param)
                if parameter_type:
                    exposed[key]["type"] = parameter_type
            instance_params[key] = node["params"].pop(param)
    return instance_params


def parameter_types(bundle, node, parent=None):
    """Parameter name -> declared type of a template node or component instance."""
    if node.get("component"):
        parameters = bundle["components"].get(node["component"], {}).get("parameters", {})
        return {name: p["type"] for name, p in parameters.items() if isinstance(p, dict) and p.get("type")}
    try:
        return {
            p["name"]: p["type"]
            for p in parse_template(node_sql(bundle, node, parent), node.get("language", "sql"))["parameters"]
        }
    except Problem:
        return {}


def import_definition(destination, source, kind, identity, origin):
    result = copy.deepcopy(destination)
    remap = {}
    python_imported = False

    def transfer(category, key):
        nonlocal python_imported
        if (category, key) in remap:
            return remap[(category, key)]
        if key not in source[category]:
            raise Problem(f"Missing imported definition: {key}")
        new_id = uid("template_" if category == "templates" else "component_")
        if category == "templates" and key.endswith(".py"):
            new_id += ".py"
            python_imported = True
        remap[(category, key)] = new_id
        value = copy.deepcopy(source[category][key])
        if category == "components":
            value.update(id=new_id, origin=origin)
            prefixes = component_paths(source).get(key, [])
            if prefixes:
                prefix = prefixes[0]
                for section in DOCUMENTATION_SECTIONS:
                    for path, text in project_schema.documentation(source, section).items():
                        if path.startswith(prefix):
                            value.setdefault("documentation", {}).setdefault(section, {})[
                                path[len(prefix) :]
                            ] = copy.deepcopy(text)
                for path, entry in semantics.of_component(source, prefix).items():
                    value.setdefault("semantics", {})[path] = copy.deepcopy(entry)
            for node in value["nodes"]:
                python_imported |= node.get("language") == "python"
                if not node.get("component") and (
                    preset := node.get("preset") or node.get("template") or node.get("origin")
                ):
                    node["preset"] = preset
                if not node.get("component") and not node.get("template"):
                    result.setdefault("node_sql", {})[
                        code_path(node["id"], new_id, node.get("language", "sql"))
                    ] = node_sql(source, node, key)
                    # An imported copy never points at an unrelated template with the same ID.
                    node.pop("origin", None)
                else:
                    field = "component" if node.get("component") else "template"
                    node[field] = transfer("components" if field == "component" else "templates", node[field])
        result[category][new_id] = value
        return new_id

    imported = transfer(kind, identity)
    if python_imported:
        required = tomllib.loads(source.get("pyproject") or "").get("project", {}).get("dependencies", [])
        available = {
            requirement_name(item)
            for item in tomllib.loads(destination.get("pyproject") or "")
            .get("project", {})
            .get("dependencies", [])
        }
        # Names only: versions are resolved by this project's lock.
        missing = [item for item in required if requirement_name(item) not in available]
        if missing:
            raise Problem(
                "The imported Python component requires project dependencies: "
                + ", ".join(missing)
                + ". Add them to this project's pyproject.toml before importing.",
                422,
            )
        for name, text in source.get("python_helpers", {}).items():
            helpers = result.setdefault("python_helpers", {})
            if name in helpers and helpers[name] != text:
                raise Problem(f"The imported Python helper conflicts with modules/{name}", 422)
            helpers[name] = text
    return result, imported


def component_paths(bundle):
    """Return every instance path without requiring valid SQL or input wiring."""
    result = {}

    def visit(graph, prefix="", stack=()):
        for node in graph.get("nodes", []):
            identity = node.get("component")
            if identity and identity in bundle["components"] and identity not in stack:
                path = prefix + node["id"] + "::"
                result.setdefault(identity, []).append(path)
                visit(bundle["components"][identity], path, (*stack, identity))

    visit(bundle["flow"])
    return result


def reconcile_documentation(previous, current):
    """Seed new component instances with their definition's documentation and semantics, and prune
    the documentation and named documents of deleted nodes.

    A definition's documentation applies only to the instances that a change creates or
    imports: afterwards an instance's documentation is its own, and a description cleared or
    deleted there stays so. Descriptions of nodes the definition no longer has are not copied.
    """
    documentation = current.setdefault("documentation", {})
    # Malformed sections are reported by validation and left as written.
    if not isinstance(documentation, dict):
        return
    old_paths = component_paths(previous) if previous else {}
    for identity, prefixes in component_paths(current).items():
        definition = current["components"][identity]
        created = [prefix for prefix in prefixes if prefix not in old_paths.get(identity, [])]
        nodes = {node.get("id") for node in definition.get("nodes", [])}
        for section in DOCUMENTATION_SECTIONS:
            seeds = {
                prefix + key: value
                for key, value in project_schema.documentation(definition, section).items()
                if key.partition(":")[0] in nodes
                for prefix in created
            }
            values = documentation.setdefault(section, {}) if seeds else None
            if isinstance(values, dict):
                for key, value in seeds.items():
                    values.setdefault(key, copy.deepcopy(value))
        seeds = {
            prefix + key: value
            for key, value in semantics.readable(definition).items()
            if key.partition(":")[0] in nodes
            for prefix in created
        }
        if seeds and isinstance(entries := current.get("semantics") or {}, dict):
            current["semantics"] = {**copy.deepcopy(seeds), **entries}
    if not previous:
        return
    pairs = [(previous["flow"], current["flow"], [""])]
    pairs.extend(
        (old, current["components"][key], old_paths.get(key, []))
        for key, old in previous["components"].items()
        if key in current["components"]
    )
    for before, after, prefixes in pairs:
        removed = {n["id"] for n in before.get("nodes", [])} - {n["id"] for n in after.get("nodes", [])}
        owners = [prefix + node for prefix in prefixes for node in removed]
        for spec in project_files.NAMED:
            named_documents.prune(current.get(spec.section), owners)
        for section in DOCUMENTATION_SECTIONS:
            values = documentation.get(section, {})
            if not isinstance(values, dict):
                continue
            for key in list(values):
                if any(key == owner or key.startswith(owner + ":") for owner in owners):
                    del values[key]
