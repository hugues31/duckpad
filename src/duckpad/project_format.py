"""The project file format: one version in flow.json, refused when newer, migrated when older.

A project written by an earlier release is read through the migration chain in memory; the next
save writes the current format. Tags and other read-only worktrees keep their files as they are
and are migrated each time they are read, so every migration step must accept its own output.
"""

import json
import re

from . import __version__
from .json_read import loads
from .python_nodes import SIGNATURE
from .templates import directive, parse_parameter
from .types import Files, Record
from .util import Problem

# The format this release reads and writes. Raise it, and append a step to MIGRATIONS, when a
# release changes what a project file means: older releases then refuse the project instead of
# dropping or misreading the change.
FORMAT = 1


def problem(message: str) -> Problem:
    return Problem(message, 422, [{"file": "flow.json", "code": "project_format", "message": message}])


def version(flow: object) -> int:
    """The format of a flow.json value; files without a marker predate format 1."""
    if not isinstance(flow, dict) or "format" not in flow:
        return 0
    value = flow["format"]
    if type(value) is not int or value < 1:
        raise problem(f"format must be a positive integer, not {value!r}")
    if value > FORMAT:
        raise problem(
            f"This project uses project format {value}, written by a newer Duckpad release. "
            f"Duckpad {__version__} reads formats up to {FORMAT}: open the project with a newer release."
        )
    return value


def files_version(files: Files) -> int | None:
    """The format of project files; None when flow.json is not JSON, which reading them reports."""
    try:
        flow = loads(files["flow.json"]) if "flow.json" in files else None
    except ValueError:
        return None
    return version(flow)


def check_files(files: Files) -> None:
    """Refuse files whose flow.json declares a format this release cannot read.

    Saves call it on the files they would overwrite and on the proposal: a newer project is
    never rewritten by a release that would drop what it does not know.
    """
    files_version(files)


def graphs(bundle: Record) -> list[Record]:
    """flow.json and every component definition that is a JSON object."""
    found = [bundle.get("flow"), *(bundle.get("components") or {}).values()]
    return [graph for graph in found if isinstance(graph, dict)]


def nodes(graph: Record) -> list[Record]:
    return [node for node in graph.get("nodes") or [] if isinstance(node, dict)]


# How releases before format 1 read `-- @param name: type = default`: the default ran to the end
# of the line, and one that was not JSON was text, without its quotes.
EARLIER_PARAMETER = re.compile(r"(\w+)\s*:\s*([^=]+?)(?:\s*=\s*(.*))?")


def json_default(line: str) -> str:
    """A `-- @param` line whose default an earlier release read as text, with that text in JSON.

    Only a line the current grammar refuses changes, and only when the new line declares the same
    parameter with the same default; any other line stays for validation to report.
    """
    found = directive(line)
    earlier = EARLIER_PARAMETER.fullmatch(found[1]) if found and found[0] == "param" else None
    if not earlier or earlier[3] is None:
        return line
    try:
        parse_parameter(earlier[0])
        return line
    except Problem:
        pass
    try:
        json.loads(earlier[3])
        return line  # A JSON default the grammar refuses for another reason.
    except ValueError:
        pass
    text = earlier[3].strip("'\"")
    start = line.rindex(earlier[3])
    candidate = line[:start] + json.dumps(text, ensure_ascii=False) + line[start + len(earlier[3]) :]
    try:
        parameter = parse_parameter(directive(candidate)[1])
    except Problem:
        return line
    return candidate if (parameter["name"], parameter.get("default")) == (earlier[1], text) else line


def unversioned(bundle: Record) -> None:
    """Format 0, before any marker: the shapes 0.30.0 and earlier releases wrote."""
    from .python_environment import migrate_manifest

    if isinstance(bundle.get("pyproject"), str):
        bundle["pyproject"] = migrate_manifest(bundle["pyproject"])
    documentation = bundle.get("documentation")
    # Project prose moved to README.md; with a README already written, the entry stays reported.
    if (
        isinstance(documentation, dict)
        and isinstance(documentation.get("project"), str)
        and not (bundle.get("readme") or "").strip()
    ):
        bundle["readme"] = documentation.pop("project")
    for section in ("node_sql", "templates"):
        texts = bundle.get(section)
        if not isinstance(texts, dict):
            continue
        for key, text in texts.items():
            if isinstance(text, str) and not key.endswith(".py"):
                texts[key] = "".join(map(json_default, text.splitlines(keepends=True)))
    for graph in graphs(bundle):
        for edge in graph.get("edges") or []:
            if isinstance(edge, dict):
                for old, new in (("sourceHandle", "source_handle"), ("targetHandle", "target_handle")):
                    if old in edge and new not in edge:
                        edge[new] = edge.pop(old)
        for node in nodes(graph):
            contract = node.get("python_contract")
            # Releases before format 1 kept the whole contract; flow.json keeps the signature.
            if isinstance(contract, dict) and node.get("language") == "python":
                node["python_contract"] = {key: contract[key] for key in SIGNATURE if key in contract}
                parameters = contract.get("parameters")
                if isinstance(parameters, list):
                    node["python_contract"]["parameters"] = [
                        {key: p[key] for key in ("name", "type") if key in p} if isinstance(p, dict) else p
                        for p in parameters
                    ]


# MIGRATIONS[n] turns format n into format n + 1, in place.
MIGRATIONS = (unversioned,)
assert len(MIGRATIONS) == FORMAT


def migrate(bundle: Record) -> None:
    """Refuse a newer format and bring an older one to FORMAT, in place, before any validation.

    The marker belongs to the files: a bundle holds the current format, without one.
    """
    flow = bundle.get("flow")
    start = version(flow)
    for step in MIGRATIONS[start:]:
        step(bundle)
    if isinstance(flow, dict):
        flow.pop("format", None)
