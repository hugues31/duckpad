"""Project variables: typed values declared in variables.json and used by root flow parameters.

A parameter of the root flow, including an exposed parameter of a component instance, takes a
variable's value with `{"$var": "name"}`. Binding replaces the reference with the value of the
selected environment before fingerprinting and compilation. The fingerprint therefore covers the
JSON type and value actually bound: renaming a variable or editing its description never
invalidates a result, and promoting a literal to a variable holding the same value keeps it valid.

Expression parameters can also reference variables inside their text, as `{{ var.name }}`.
Binding resolves each reference without changing the text; compilation turns it into a named
DuckDB parameter holding the typed value, and fingerprints cover the type and value in its place.
Shared result view filters reference variables the same way: they count as usages and follow
renames.
"""

import copy
import json
import re
from collections.abc import Iterable

from . import json_document
from .node_code import template_path
from .node_names import graph_names, name_text, node_name_parts
from .project_files import VARIABLES as DOCUMENT
from .templates import VARIABLE_REFERENCE, directives, parse_parameter
from .types import Record
from .util import Problem
from .value_types import base_type, check_value, options

FILE = DOCUMENT.file
KEY = "$var"
NAME = re.compile(r"[a-z][a-z0-9_]*")
FIELDS = {"type", "description", "default", "environments", "from"}
# A run's launch values, set on its copy of the bundle; never a project file.
LAUNCH_VALUES = "launch_values"
SCALAR_TYPES = ("text", "number", "boolean", "date", "identifier")
LIST_TYPE = re.compile(r"list\s*<\s*(text|number)\s*>")
CHOICE_TYPE = re.compile(r"choice\s*\((.*)\)")
# `{{ var.name }}` inside expression parameters; templates and components never accept them.
EXPRESSION_REFERENCE = VARIABLE_REFERENCE
EXPRESSION_PARAMETERS = (
    "expression",
    "expressions",
    "conditions",
    "join_keys",
    "joined_columns",
    "group_columns",
    "measures",
    "ordering",
    "columns",
)
REFERENCE_PARAMETERS = (*EXPRESSION_PARAMETERS, "file", "destination")
# Variable types an expression can reference: each becomes a DuckDB parameter of the same type.
EXPRESSION_TYPES = ("text", "number", "boolean", "date", "choice")
SECRET_HINTS = ("password", "passwd", "secret", "token", "apikey", "api_key", "credential", "private_key")
# Parameter types each variable type binds to. Choices also bind to choice and keyword
# parameters offering every option, and lists to the same list type.
BINDABLE = {
    "text": ("text", "file", "destination"),
    "number": ("number",),
    "boolean": ("boolean",),
    "date": ("date",),
    "identifier": ("identifier", "column"),
    "choice": ("text",),
}


def reference(value):
    """The variable named by a parameter value such as `{"$var": "order_status"}`, else None."""
    if isinstance(value, dict) and len(value) == 1 and isinstance(value.get(KEY), str):
        return value[KEY]
    return None


def references(params):
    """Parameter name -> variable name for the bound parameters of a node."""
    if not isinstance(params, dict):
        return {}
    return {param: name for param, value in params.items() if (name := reference(value)) is not None}


def parameter_texts(value):
    """The texts of a parameter value that can hold expression references, guided settings included."""
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return [text for item in items for text in parameter_texts(item)]


def expression_references(value):
    """Variable names referenced as `{{ var.name }}` in a parameter value, each once, in order."""
    return list(
        dict.fromkeys(name for text in parameter_texts(value) for name in EXPRESSION_REFERENCE.findall(text))
    )


def referenced(params):
    """Parameter name -> variable names referenced inside its text, for the parameters that have some."""
    if not isinstance(params, dict):
        return {}
    return {param: names for param, value in params.items() if (names := expression_references(value))}


def substitute(value, replace):
    """A parameter value with each `{{ var.name }}` replaced by `replace(name)`."""
    if isinstance(value, list):
        return [substitute(item, replace) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, replace) for key, item in value.items()}
    return (
        EXPRESSION_REFERENCE.sub(lambda match: replace(match[1]), value) if isinstance(value, str) else value
    )


read = DOCUMENT.read
write = DOCUMENT.write


def normalized_type(type_name):
    """A declared variable type in canonical form, or None when it is not a variable type."""
    if not isinstance(type_name, str):
        return None
    text = type_name.strip()
    if text in SCALAR_TYPES:
        return text
    if match := LIST_TYPE.fullmatch(text):
        return f"list<{match[1]}>"
    if match := CHOICE_TYPE.fullmatch(text):
        values = [value.strip() for value in match[1].split("|")]
        if all(values) and len(set(values)) == len(values) and not any(c in match[1] for c in "()"):
            return f"choice({'|'.join(values)})"
    return None


def declarations(bundle):
    """Parse variable declarations, raising Problem for an invalid document.

    Each variable holds its canonical type, description, environment values and optional
    default, plus `errors`: the default or environment keys whose value does not match the
    type. A file error makes every variable unavailable.
    """
    raw = DOCUMENT.declarations(bundle.get("variables"))
    result = {}
    for name, declaration in raw.items():
        if not NAME.fullmatch(name):
            raise Problem(
                f"Invalid variable name {name!r}: use lowercase letters, digits and underscores, starting with a letter",
                422,
            )
        if not isinstance(declaration, dict):
            raise Problem(f"Variable {name} must be an object with a type", 422)
        type_name = normalized_type(declaration.get("type"))
        if type_name is None:
            raise Problem(
                f"Variable {name} has an unknown type {declaration.get('type')!r}. Use text, number, boolean, date, choice(a|b), identifier, list<text> or list<number>.",
                422,
            )
        description = declaration.get("description", "")
        environments = declaration.get("environments", {})
        if not isinstance(description, str):
            raise Problem(f"Variable {name}: the description must be text", 422)
        if "from" in declaration:
            errors = {}
            forbidden = declaration.keys() & {"default", "environments"}
            if forbidden:
                errors["source"] = "Computed variables forbid default and environments, even empty or null"
            result[name] = {
                "type": type_name,
                "description": description,
                "from": copy.deepcopy(declaration["from"]),
                "environments": {},
                "errors": errors,
            }
            continue
        if not isinstance(environments, dict):
            raise Problem(f"Variable {name}: environments must be an object of values", 422)
        errors = {}
        if "default" in declaration:
            message = check_value(type_name, declaration["default"])
            if message:
                errors["default"] = f"invalid default value, {message}"
        for environment, value in environments.items():
            message = check_value(type_name, value)
            if message:
                errors["environment:" + environment] = f"invalid value for {environment}, {message}"
        result[name] = {
            "type": type_name,
            "description": description,
            **({"default": declaration["default"]} if "default" in declaration else {}),
            "environments": environments,
            "errors": errors,
        }
    for name, value in (bundle.get(LAUNCH_VALUES) or {}).items():
        if name in result and "from" not in result[name]:
            result[name]["launch"] = value
    return result


def field_warnings(bundle):
    """Unknown fields of variable declarations, which saves keep as written and runs ignore."""
    try:
        raw = DOCUMENT.declarations(bundle.get("variables"))
    except Problem:
        return []
    return [
        json_document.unknown_field(FILE, f"variable {name}", field)
        for name, declaration in sorted(raw.items())
        if isinstance(declaration, dict)
        for field in sorted(declaration.keys() - FIELDS)
    ]


def apply_launch_values(bundle, values):
    """Set values of ordinary variables for one run; variables.json never changes.

    The values replace the environment values for every node of the run, so fingerprints,
    history and lineage show them, with the source `launch`.
    """
    if not values:
        return
    variables, file_error = inspect_declarations(bundle)
    for name, value in values.items():
        variable = variables.get(name)
        if variable is None or "from" in variable:
            reason = file_error or f"{name} is not an ordinary variable of this version"
            raise Problem(f"Launch value {name}: {reason}", 422)
        if message := check_value(variable["type"], value):
            raise Problem(f"Launch value {name}: {message}", 422)
    bundle[LAUNCH_VALUES] = copy.deepcopy(values)


def inspect_declarations(bundle):
    """Collect a declaration error when an editor or tolerant planner needs partial results."""
    try:
        return declarations(bundle), None
    except Problem as error:
        return {}, str(error)


def resolve(variable, environment, computed=None):
    """`{"value", "source"}` of a variable in an environment, or `{"error"}` when it has no valid value."""
    if "from" in variable:
        if computed is not None:
            return copy.deepcopy(computed)
        return {
            "state": "unavailable",
            "source": "node",
            "from": copy.deepcopy(variable["from"]),
            "code": "value_not_calculated",
            "error": "value not calculated; run the value source",
        }
    if "launch" in variable:
        return {"value": copy.deepcopy(variable["launch"]), "source": "launch"}
    if environment in variable["environments"]:
        source, key, value = (
            "environment",
            "environment:" + environment,
            variable["environments"][environment],
        )
    elif "default" in variable:
        source, key, value = "default", "default", variable["default"]
    else:
        return {"error": f"no value in {environment}"}
    if key in variable["errors"]:
        return {"error": variable["errors"][key]}
    return {"value": copy.deepcopy(value), "source": source}


def compatible(variable_type, parameter_type):
    kind, target = base_type(variable_type), base_type(parameter_type)
    if kind == "list":
        return re.sub(r"\s+", "", parameter_type) == variable_type
    if target in BINDABLE.get(kind, ()):
        return True
    if kind == "choice" and target in ("choice", "keyword"):
        offered = options(parameter_type)
        return (target == "choice" and not offered) or set(options(variable_type)) <= set(offered)
    return False


def template_references(text):
    """Variable references written in a template, which must not depend on a project."""
    found = [f"{{{{ var.{name} }}}}" for name in EXPRESSION_REFERENCE.findall(text or "")]
    for kind, value in directives(text):
        if kind == "param":
            try:
                parameter = parse_parameter(value)
            except Problem:
                continue
            if reference(parameter.get("default")) is not None:
                found.append(f"default of {parameter['name']}")
    return found


def component_references(definition):
    """Variable references written in a component definition, which must not depend on a project."""
    if not isinstance(definition, dict):
        return []
    nodes = definition.get("nodes", [])
    found = [
        f"{node.get('id')}.{param}"
        for node in (nodes if isinstance(nodes, list) else [])
        if isinstance(node, dict)
        for param in sorted(references(node.get("params")).keys() | referenced(node.get("params")).keys())
    ]
    parameters = definition.get("parameters", {})
    if isinstance(parameters, dict):
        found += [
            f"default of {name}"
            for name, parameter in parameters.items()
            if isinstance(parameter, dict)
            and (
                reference(parameter.get("default")) is not None
                or expression_references(parameter.get("default"))
            )
        ]
    return found


def definition_problems(bundle):
    """Errors on templates and component definitions that reference variables."""
    problems = []
    for key, text in sorted(bundle.get("templates", {}).items()):
        if not key.endswith(".py") and (found := template_references(text)):
            problems.append(
                {
                    "file": template_path(key),
                    "message": f"Templates cannot reference project variables ({', '.join(found)}). "
                    "Declare a parameter, then bind it to the variable on the node in the flow.",
                }
            )
    for path, text in sorted(bundle.get("node_sql", {}).items()):
        if not path.endswith(".py") and (found := template_references(text)):
            problems.append(
                {
                    "file": path,
                    "message": f"Node code cannot reference project variables ({', '.join(found)}). "
                    "Declare a parameter, then bind it to the variable on the node in the flow.",
                }
            )
    for key, definition in sorted(bundle.get("components", {}).items()):
        if found := component_references(definition):
            problems.append(
                {
                    "file": f"components/{key}.json",
                    "message": "Component definitions cannot reference project variables "
                    f"({', '.join(found)}). Expose the parameter, then bind it to the variable "
                    "on the component instance.",
                }
            )
    return problems


def definition_chain(bundle, key):
    """Component IDs that an expanded node key passes through, outermost first."""
    graph, chain = bundle["flow"], []
    for part in key.split("::")[:-1]:
        node = next((n for n in graph.get("nodes", []) if n.get("id") == part), None)
        identity = node.get("component") if node else None
        if identity not in bundle.get("components", {}):
            break
        chain.append(identity)
        graph = bundle["components"][identity]
    return chain


def exposed_types(bundle, key, param):
    """`(component, parameter, type)` of the typed exposed parameters that carry a leaf parameter.

    Expansion copies an instance's exposed parameter value to its targets, possibly through
    nested instances. Walking back from the leaf, each exposed parameter on the way is a
    contract that a variable bound on the root instance must meet, like the template parameter.
    """
    parts, chain, result = key.split("::"), definition_chain(bundle, key), []
    for index in reversed(range(len(chain))):
        parameters = bundle["components"][chain[index]].get("parameters", {})
        target = (parts[index + 1], param)
        carriers = [
            name
            for name, parameter in (parameters.items() if isinstance(parameters, dict) else ())
            if isinstance(parameter, dict)
            and isinstance(parameter.get("targets"), list)
            and any(
                isinstance(t, dict) and (t.get("node"), t.get("param")) == target
                for t in parameter["targets"]
            )
        ]
        if not carriers:
            break
        # Like expansion, the last exposed parameter targeting the same parameter wins.
        param = carriers[-1]
        if isinstance(type_name := parameters[param].get("type"), str):
            result.append((chain[index], param, type_name))
    return result


def unportable(bundle):
    """IDs of the components and templates whose definitions reference variables themselves."""
    return (
        {key for key, definition in bundle.get("components", {}).items() if component_references(definition)},
        {
            key
            for key, text in bundle.get("templates", {}).items()
            if not key.endswith(".py") and template_references(text)
        },
    )


def portability_error(bundle, node, excluded):
    """The error of a node built from a definition that references variables, else None.

    Only the root flow binds variables. Every node of such a definition is blocked, so no
    reference is ever resolved from a template or component.
    """
    components, templates = excluded
    for identity in definition_chain(bundle, node["id"]):
        if identity in components:
            return (
                f"Component {identity} references project variables. Expose the parameter, then bind "
                "it to the variable on the component instance."
            )
    if (
        node.get("language") != "python"
        and not node.get("template")
        and template_references(node.get("template_sql", ""))
    ):
        return "Node code references project variables. Declare a parameter, then bind it to the variable on the node in the flow."
    if node.get("template") in templates:
        return (
            f"Template {node['template']} references project variables. Declare a parameter, then "
            "bind it to the variable on the node in the flow."
        )
    return None


def reference_error(bundle, variables, file_error, node, param, name):
    """Why a node parameter cannot take a variable in any environment, else None."""
    if file_error:
        return f"Cannot bind {param} to variable {name}: {file_error}"
    if name not in variables:
        return f"Parameter {param} references undeclared variable {name}"
    parameter = next((p for p in node["parsed"]["parameters"] if p["name"] == param), None)
    variable_type = variables[name]["type"]
    contracts = [(None, param, parameter["type"])] if parameter else []
    for component, target, type_name in contracts + exposed_types(bundle, node["id"], param):
        if not compatible(variable_type, type_name):
            where = f" of component {component}" if component else ""
            return f"Variable {name} ({variable_type}) cannot be bound to parameter {target}{where} ({type_name})"
    return None


def expression_error(variables, file_error, parameter, name):
    """Why a `{{ var.name }}` reference inside a node parameter cannot take a value in any environment."""
    param, type_name = parameter["name"], parameter["type"]
    if base_type(type_name) not in REFERENCE_PARAMETERS:
        return (
            f"Parameter {param} ({type_name}) cannot reference variable {name} inside its text: only "
            "expression and path parameters can. Bind the whole parameter to the variable instead."
        )
    if file_error:
        return f"Cannot use variable {name} in {param}: {file_error}"
    if name not in variables:
        return f"Parameter {param} references undeclared variable {name}"
    variable_type = variables[name]["type"]
    kind = base_type(variable_type)
    if kind == "identifier":
        return (
            f"Variable {name} (identifier) cannot be used inside expression {param}. Bind it to a column "
            "or identifier parameter instead."
        )
    if kind not in EXPRESSION_TYPES:
        return (
            f"Variable {name} ({variable_type}) cannot be used inside expression {param}. Bind it to a "
            "parameter of the same list type instead."
        )
    return None


def expression_references_of(node):
    """Declared parameter -> variable names referenced inside its text, for an expanded node.

    Compilation ignores undeclared parameters, so their text references nothing.
    """
    declared = {p["name"] for p in node["parsed"]["parameters"]}
    return {param: names for param, names in referenced(node.get("params")).items() if param in declared}


def names_used(node):
    """Variable names an expanded node binds to parameters or references in their text."""
    names = set(references(node.get("params")).values())
    names.update(name for refs in expression_references_of(node).values() for name in refs)
    return names


def problems(bundle):
    """Errors of variables.json and of references inside definitions. Warnings are separate."""
    variables, file_error = inspect_declarations(bundle)
    if file_error:
        result = [{"file": FILE, "message": file_error}]
    else:
        result = [
            {"file": FILE, "variable": name, "message": f"Variable {name}: {message}"}
            for name, variable in sorted(variables.items())
            for message in variable["errors"].values()
        ]
    return result + definition_problems(bundle)


def node_problems(bundle, nodes):
    """Environment-independent errors of the bound parameters and expression references of expanded nodes."""
    variables, file_error = inspect_declarations(bundle)
    excluded = unportable(bundle)
    result = []
    for key, node in nodes.items():
        bound, texts = references(node.get("params")), expression_references_of(node)
        if not (bound or texts) or node.get("error"):
            continue
        if portability_error(bundle, node, excluded):
            # Reported once, on the definition.
            continue
        parameters = {p["name"]: p for p in node["parsed"]["parameters"]}
        messages = [
            (param, reference_error(bundle, variables, None, node, param, name))
            for param, name in sorted(bound.items())
            if not file_error
        ]
        for param, names in sorted(texts.items()):
            # A file error is reported once, on the file; a misplaced reference does not depend on it.
            if not file_error or base_type(parameters[param]["type"]) not in REFERENCE_PARAMETERS:
                messages += [
                    (param, expression_error(variables, None, parameters[param], name)) for name in names
                ]
        result += [
            {"file": "flow.json", "node": key, "parameter": param, "message": message}
            for param, message in messages
            if message
        ]
    return result


def bind(bundle, nodes, environment, computed=None):
    """Replace the variable references of expanded nodes with their values in an environment.

    Each bound node records `variables`: parameter -> name, type, and value and source, or the
    binding error. A binding error becomes the node's error, which blocks the node and its
    descendants in that environment only; its parameter is unset so it is never compiled.

    Expression parameters keep their text. Their `{{ var.name }}` references are recorded in
    `references`: parameter -> list of the same bindings, in order of first appearance.
    """
    variables, file_error = inspect_declarations(bundle)
    excluded = unportable(bundle)

    def resolved(name, message):
        variable = variables.get(name)
        binding = {"name": name, "type": variable["type"] if variable else None}
        if message is None:
            value = resolve(variable, environment, (computed or {}).get(name))
            binding.update(value)
            if "error" in value:
                message = f"Variable {name}: {value['error']}"
        if message:
            binding["error"] = message
        return binding

    for node in nodes.values():
        portability = portability_error(bundle, node, excluded) if any(excluded) else None
        if portability and not node.get("error"):
            node["error"] = portability
        bound, texts = references(node.get("params")), expression_references_of(node)
        if not (bound or texts):
            continue
        errors = [portability] if portability else []
        if bound:
            node["variables"] = {}
        for param, name in sorted(bound.items()):
            binding = resolved(
                name, portability or reference_error(bundle, variables, file_error, node, param, name)
            )
            node["params"][param] = binding.get("value")
            node["variables"][param] = binding
        if texts:
            parameters = {p["name"]: p for p in node["parsed"]["parameters"]}
            node["references"] = {
                param: [
                    resolved(
                        name, portability or expression_error(variables, file_error, parameters[param], name)
                    )
                    for name in names
                ]
                for param, names in sorted(texts.items())
            }
        for binding in [*node.get("variables", {}).values(), *expression_bindings(node)]:
            if "error" in binding and binding["error"] not in errors:
                errors.append(binding["error"])
        if errors and not node.get("error"):
            node["error"] = "; ".join(errors)
    return nodes


def expression_bindings(node):
    """The bindings of a bound node's expression references, across its parameters."""
    return [binding for bindings in node.get("references", {}).values() for binding in bindings]


def expression_values(node):
    """Variable name -> type and value, for the expression references of a bound node to compile."""
    return {
        binding["name"]: {"type": binding["type"], "value": binding["value"]}
        for binding in expression_bindings(node)
        if "value" in binding
    }


def used(
    bundle: Record,
    nodes: dict[str, Record],
    keys: Iterable[str],
    environment: str,
    computed: Record | None = None,
) -> Record:
    """Variables used by bound nodes: name -> type, and value and source or the reason it has none."""
    variables, file_error = inspect_declarations(bundle)
    names = sorted(
        {
            b["name"]
            for key in keys
            for b in [*nodes[key].get("variables", {}).values(), *expression_bindings(nodes[key])]
        }
    )
    result = {}
    for name in names:
        if name in variables:
            result[name] = {
                "type": variables[name]["type"],
                **resolve(variables[name], environment, (computed or {}).get(name)),
            }
        else:
            result[name] = {"type": None, "error": file_error or "undeclared variable"}
    return result


def run_usages(node):
    """What a run records about a node's variables: bound parameters, and expression references."""
    result = {}
    if node.get("variables"):
        result["variables"] = {param: binding["name"] for param, binding in node["variables"].items()}
    if node.get("references"):
        result["references"] = {
            param: [binding["name"] for binding in bindings] for param, bindings in node["references"].items()
        }
    return result


def annotate(statements: list[Record], node: Record) -> list[Record]:
    """List the variables of a node's bound parameters and expressions next to its compiled statements.

    An expression reference also names the DuckDB parameter that binds its value in a statement.
    """
    bound = [{"parameter": param, **binding} for param, binding in sorted(node.get("variables", {}).items())]
    texts = [
        {"parameter": param, **binding}
        for param, bindings in sorted(node.get("references", {}).items())
        for binding in bindings
    ]
    if bound or texts:
        for statement in statements:
            placeholders = {name: key for key, name in statement.get("variable_bindings", {}).items()}
            statement["variables"] = copy.deepcopy(bound) + [
                {
                    **copy.deepcopy(item),
                    **({"binding": placeholders[item["name"]]} if item["name"] in placeholders else {}),
                }
                for item in texts
            ]
    return statements


def filtered_views(bundle):
    """(output, view) for each shared result view with a filter, read leniently.

    A view filter references variables like an expression parameter. An invalid views.json
    still counts, so a broken view never lets the variable it filters on be deleted.
    """
    saved = bundle.get("views")
    for output, views in saved.items() if isinstance(saved, dict) else []:
        for view in views if isinstance(views, list) else []:
            if isinstance(view, dict) and "filter" in view:
                yield output, view


def usages(bundle):
    """Variable name -> the root flow node parameters and shared result view filters using it.

    A view usage names the node whose output the view shows, `output` and the `view` name
    instead of a parameter.
    """
    result: dict[str, list[Record]] = {}
    captions = graph_names(bundle)
    for node in bundle["flow"].get("nodes", []):
        caption = captions[node["id"]]
        usage = {"node": node["id"], "label": name_text(caption), "name": caption}
        for param, name in sorted(references(node.get("params")).items()):
            result.setdefault(name, []).append({**usage, "param": param})
        for param, names in sorted(referenced(node.get("params")).items()):
            for name in names:
                result.setdefault(name, []).append({**usage, "param": param, "expression": True})
    for output, view in filtered_views(bundle):
        owner = output.rpartition(":")[0]
        caption = node_name_parts(bundle, owner)
        title = view.get("name")
        usage = {
            "node": owner,
            "label": name_text(caption),
            "name": caption,
            "output": output,
            "view": title if isinstance(title, str) else "",
        }
        for name in expression_references(view["filter"]):
            result.setdefault(name, []).append(dict(usage))
    return result


def warnings(bundle, environments):
    """Non-blocking advice: values for environments this instance lacks, and secret-like names."""
    variables, _ = inspect_declarations(bundle)
    result = []
    for name, variable in sorted(variables.items()):
        result += [
            {
                "file": FILE,
                "variable": name,
                "message": f"Variable {name} has a value for {environment}, which is not an "
                "environment of this instance",
            }
            for environment in sorted(variable["environments"])
            if environment not in environments
        ]
        if any(hint in name for hint in SECRET_HINTS):
            result.append(
                {
                    "file": FILE,
                    "variable": name,
                    "message": f"Variable {name} looks like a credential. Variables are visible in Git, "
                    "compiled SQL and run history; keep secrets in a connection.",
                }
            )
    return result


def summary(bundle, environments, computed=None):
    """A bundle's variables for the interface: values per environment, usages and diagnostics."""
    variables, file_error = inspect_declarations(bundle)
    used_by = usages(bundle)
    advice = warnings(bundle, environments)
    return {
        "file_error": file_error,
        "declarations": {
            name: {
                **{k: copy.deepcopy(v) for k, v in variable.items() if k != "errors"},
                "errors": list(variable["errors"].values()),
                "warnings": [w["message"] for w in advice if w["variable"] == name],
                "values": {
                    environment: resolve(
                        variable, environment, (computed or {}).get(environment, {}).get(name)
                    )
                    for environment in environments
                },
                "usages": used_by.get(name, []),
            }
            for name, variable in variables.items()
        },
        "undeclared": {name: found for name, found in used_by.items() if name not in variables},
        "diagnostics": problems(bundle),
        "warnings": advice,
    }


def rename(bundle, old, new):
    """A copy of a bundle with a declared variable and its root flow and view references renamed."""
    variables, file_error = inspect_declarations(bundle)
    if file_error:
        raise Problem(f"Correct {FILE} before renaming a variable: {file_error}", 422)
    if old not in variables:
        raise Problem(f"Variable {old} not found", 404)
    if not NAME.fullmatch(new):
        raise Problem("Variable names use lowercase letters, digits and underscores, starting with a letter")
    if new != old and new in variables:
        raise Problem(f"A variable named {new} already exists", 409)
    result = copy.deepcopy(bundle)
    result["variables"] = {
        (new if name == old else name): value for name, value in result["variables"].items()
    }

    def renamed(name):
        return f"{{{{ var.{new if name == old else name} }}}}"

    for node in result["flow"].get("nodes", []):
        for param, name in references(node.get("params")).items():
            if name == old:
                node["params"][param] = {KEY: new}
        for param in referenced(node.get("params")):
            node["params"][param] = substitute(node["params"][param], renamed)
    # Shared result views filter with the same references.
    for _, view in filtered_views(result):
        view["filter"] = substitute(view["filter"], renamed)
    return result


def computation(bundle, nodes):
    """Replace references with what their variables compute, for comparisons across environments.

    A declaration without its description stands for the variable: value changes in any
    environment affect the node, while renames and documentation edits do not.
    """
    variables, file_error = inspect_declarations(bundle)

    def computed(name):
        variable = variables.get(name)
        return (
            {k: v for k, v in variable.items() if k != "description"}
            if variable
            else file_error or "undeclared"
        )

    for node in nodes.values():
        for param, name in references(node.get("params")).items():
            node["params"][param] = {KEY: computed(name)}
        for param in referenced(node.get("params")):
            node["params"][param] = substitute(
                node["params"][param],
                lambda name: "{{ var " + json.dumps(computed(name), sort_keys=True) + " }}",
            )
    return nodes


def fingerprinted(node, params):
    """Parameters with each expression reference replaced by the type and value it binds.

    Renaming a variable keeps a fingerprint, while changing the value it binds in this
    environment changes it. Parameters without references are returned unchanged.
    """
    params = dict(params)
    for param, binding in node.get("variables", {}).items():
        if binding.get("source") == "node":
            params[param] = {key: binding[key] for key in ("type", "value", "error") if key in binding}
    bindings = {binding["name"]: binding for binding in expression_bindings(node)}
    if not bindings:
        return params

    def bound(name):
        binding = bindings[name]
        computed = {k: binding[k] for k in ("type", "value", "error") if k in binding}
        return "{{ var " + json.dumps(computed, sort_keys=True) + " }}"

    return {
        param: substitute(value, bound) if param in node["references"] else value
        for param, value in params.items()
    }
