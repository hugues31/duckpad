"""Validate document structure before any graph or reference traversal."""

import re
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic_core import PydanticCustomError

from . import identifiers, project_files
from .builtin_templates import BUILTINS
from .json_document import unknown_field
from .util import Problem

ID_RULE = "use 1 to 100 ASCII letters, digits, _ or -, not starting with -"


def grammar(pattern, name, rule):
    """A validator of one rule of the identifier grammar that states the rule when it refuses a value."""
    compiled = re.compile(pattern)

    def check(value):
        if not compiled.fullmatch(value):
            # One placeholder: braces in the refused value cannot name another one.
            message = f"{value!r} is not a valid {name}: {rule}"
            raise PydanticCustomError("identifier", "{message}", {"message": message})
        return value

    return AfterValidator(check)


Identity = Annotated[str, grammar(identifiers.ID, "ID", ID_RULE)]
TemplateIdentity = Annotated[
    str, grammar(identifiers.TEMPLATE_ID, "template ID", ID_RULE + "; add .py for Python")
]
Port = Annotated[
    str,
    grammar(
        identifiers.PORT, "port or parameter name", "start with a letter or _, then letters, digits or _"
    ),
]


def case_clashes(names, file_name=str):
    """Names whose files would be one file on a case-insensitive file system, as `a, A; b, B`."""
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(file_name(name).lower(), []).append(name)
    return "; ".join(", ".join(group) for group in groups.values() if len(group) > 1)


class Definition(BaseModel):
    """A project file object. Unknown fields stay as written: field_warnings reports them.

    Fields typed Any are known to this release and checked where they are read.
    """

    model_config = ConfigDict(extra="allow", strict=True)


class ParameterTarget(Definition):
    node: Identity
    param: Port


class PortTarget(Definition):
    node: Identity
    port: Port


class Parameter(Definition):
    targets: list[ParameterTarget] = Field(default_factory=list)
    type: str | None = None
    default: Any = None
    label: Any = None
    description: Any = None


class Documentation(Definition):
    project: str | None = None
    nodes: dict[str, str] = Field(default_factory=dict)
    datasets: dict[str, str] = Field(default_factory=dict)
    columns: dict[str, dict[str, str]] = Field(default_factory=dict)


class ContractParameter(Definition):
    name: Port
    type: str


class PythonContract(Definition):
    """The last valid signature of a Python node, which its edges and parameter values rely on.

    Saves write these fields and keep the fields of a later release. Releases before project
    formats stored the whole contract: the format 1 migration drops the rest.
    """

    inputs: list[str]
    outputs: list[str]
    parameters: list[ContractParameter]


class Node(Definition):
    id: Identity
    muted: bool = False
    params: dict[str, Any] = Field(default_factory=dict)
    template: TemplateIdentity | None = None
    component: Identity | None = None
    language: str = "sql"
    python_contract: PythonContract = Field(
        default_factory=lambda: PythonContract(inputs=[], outputs=[], parameters=[])
    )
    label: Any = None
    position: Any = None
    # The built-in a linked template came from, and the palette entry a node was added from.
    origin: Any = None
    preset: Any = None
    # Partition declarations: see partitions.py.
    partitions: Any = None
    outputs: Any = None

    @model_validator(mode="after")
    def source(self):
        if self.template and self.component:
            raise ValueError("a node cannot have both a template and a component")
        return self


class Edge(Definition):
    id: Identity
    source: Identity
    target: Identity
    source_handle: Port
    target_handle: Port


class Graph(Definition):
    id: Any = None
    name: Any = None
    description: Any = None
    partitions: Any = None
    # Descriptions a component definition seeds its instances with: documentation_problems
    # reports their shape, which leaves the project runnable.
    documentation: Any = None
    # Measures and relationships it seeds them with, checked by semantics.problems.
    semantics: Any = None
    # The project and component an imported definition came from.
    origin: Any = None
    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    parameters: dict[Port, Parameter] = Field(default_factory=dict)
    inputs: dict[Port, PortTarget] = Field(default_factory=dict)
    outputs: dict[Port, PortTarget] = Field(default_factory=dict)

    @model_validator(mode="after")
    def identities(self):
        # Node IDs name code files; edge IDs name nothing on disk.
        if clashes := case_clashes(node.id for node in self.nodes):
            raise PydanticCustomError(
                "unique", "node IDs must be unique ignoring case: {clashes}", {"clashes": clashes}
            )
        if len({edge.id for edge in self.edges}) != len(self.edges):
            raise PydanticCustomError("unique", "edge IDs must be unique")
        return self


GRAPH = TypeAdapter(Graph)
BUILTIN_IDS = {key.lower(): key for key in BUILTINS}
OBJECT = TypeAdapter(dict[str, Any])
DOCUMENTATION = TypeAdapter(Documentation)
TEXTS = TypeAdapter(dict[str, str])
TEXT = TypeAdapter(str)
# The sections keyed by an ID, which names their files.
KEYS = {
    "templates": ("template", TypeAdapter(TemplateIdentity)),
    "components": ("component", TypeAdapter(Identity)),
}


def check(adapter, value, file, subject="document"):
    try:
        adapter.validate_python(value, strict=True)
    except ValidationError as error:
        return [
            {
                "file": file,
                "code": "project_structure",
                "message": f"{'.'.join(map(str, item['loc'])) or subject}: {item['msg']}",
            }
            for item in error.errors(include_input=False, include_url=False)
        ]
    return []


def key_problems(spec, value):
    """Problems of the IDs of a section keyed by ID: each one valid, and unique ignoring case."""
    noun, adapter = KEYS[spec.section]
    errors = [error for key in value for error in check(adapter, key, spec.filename(key), "file name")]
    if spec.section == "templates":
        errors += [
            {
                "file": spec.filename(key),
                "code": "project_structure",
                "message": f"file name: {key!r} is not a valid template ID: IDs starting with "
                f"{identifiers.RESERVED_TEMPLATE_PREFIX} are kept for built-in templates",
            }
            for key in value
            if key.lower().startswith(identifiers.RESERVED_TEMPLATE_PREFIX) and key not in BUILTINS
        ]
        # Linking that built-in would add its own ID beside this one, which then clashes.
        errors += [
            {
                "file": spec.filename(key),
                "code": "project_structure",
                "message": f"file name: {key!r} is not a valid template ID: it differs from the "
                f"built-in template {BUILTIN_IDS[key.lower()]!r} only by case",
            }
            for key in value
            if key.lower() in BUILTIN_IDS and key not in BUILTINS
        ]
    if not errors and (clashes := case_clashes(value, spec.filename)):
        message = f"{noun} IDs must be unique ignoring case: {clashes}"
        errors.append({"file": spec.path, "code": "project_structure", "message": message})
    return errors


def problems(bundle):
    if not isinstance(bundle, dict):
        return [
            {
                "file": "flow.json",
                "code": "project_structure",
                "message": "A project bundle must be an object",
            }
        ]
    errors = []
    checked = set()
    for spec in project_files.FILES:
        if spec.section in checked or spec.section == "readme" or spec.document:
            continue
        checked.add(spec.section)
        value = bundle.get(spec.section)
        if spec.pattern:
            value = bundle.get(spec.section, {})
            section_errors = check(OBJECT if spec.entity == "graph" else TEXTS, value, spec.path)
            if not section_errors and spec.section in KEYS:
                section_errors = key_problems(spec, value)
            errors.extend(section_errors)
            if section_errors:
                continue
            for key, entry in value.items():
                path = spec.filename(key)
                actual = project_files.matching(path)
                if actual is None or actual.section != spec.section:
                    errors.append(
                        {
                            "file": path,
                            "code": "project_structure",
                            "message": f"Invalid path in {spec.section}",
                        }
                    )
                elif spec.entity == "graph":
                    errors.extend(check(GRAPH, entry, path))
        elif spec.entity == "graph":
            errors.extend(check(GRAPH, value, spec.path))
        elif spec.section == "documentation":
            # Descriptions never change a computation: documentation_problems reports their shape.
            errors.extend(check(OBJECT, bundle.get("documentation", {}), spec.path))
        elif value is not None:
            errors.extend(check(TEXT, value, spec.path))
    return errors


def documented(bundle):
    """documentation.json and the documentation of each component definition, with their file."""
    yield "documentation.json", (), bundle.get("documentation", {})
    for key, definition in sorted((bundle.get("components") or {}).items()):
        if isinstance(definition, dict) and definition.get("documentation") is not None:
            yield f"components/{key}.json", ("documentation",), definition["documentation"]


def documentation_problems(bundle):
    """Errors in the shape of documentation, which leave the project runnable."""
    return [
        {
            **error,
            "code": "documentation",
            "message": ".".join([*location, error["message"]]) if location else error["message"],
        }
        for file, location, value in documented(bundle)
        for error in check(DOCUMENTATION, value, file)
    ]


def documentation(bundle, section):
    """The entries of a documentation section that have their documented shape.

    The bundle keeps documentation.json as written, so that a save never loses what a reader
    skips; documentation_problems reports the rest.
    """
    documented = (bundle or {}).get("documentation")
    values = documented.get(section) if isinstance(documented, dict) else None
    if not isinstance(values, dict):
        return {}
    if section != "columns":
        return {key: value for key, value in values.items() if isinstance(value, str)}
    return {
        key: {name: text for name, text in columns.items() if isinstance(text, str)}
        for key, columns in values.items()
        if isinstance(columns, dict)
    }


def unknown_fields(model, location=()):
    """The locations of fields a validated definition kept without knowing them."""
    for key in model.model_extra or {}:
        yield (*location, key)
    for name in type(model).model_fields:
        yield from _unknown_in(getattr(model, name), (*location, name))


def _unknown_in(value, location):
    if isinstance(value, BaseModel):
        yield from unknown_fields(value, location)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _unknown_in(item, (*location, index))
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _unknown_in(item, (*location, key))


def field_warnings(bundle):
    """Unknown fields of the graphs and documentation; this release keeps them and reads past them."""
    found = []
    documents = [
        ("flow.json", GRAPH, bundle.get("flow")),
        *(
            (f"components/{key}.json", GRAPH, value)
            for key, value in sorted((bundle.get("components") or {}).items())
        ),
        *((file, DOCUMENTATION, value, location) for file, location, value in documented(bundle)),
    ]
    for file, adapter, value, *prefix in documents:
        try:
            model = adapter.validate_python(value, strict=True)
        except ValidationError:
            continue
        for location in unknown_fields(model, *prefix):
            subject = ".".join(map(str, location[:-1])) or "document"
            found.append(unknown_field(file, subject, location[-1]))
    return found


def require_structure(bundle):
    if errors := problems(bundle):
        raise Problem(
            "Invalid project structure in " + errors[0]["file"] + ": " + errors[0]["message"], 422, errors
        )
