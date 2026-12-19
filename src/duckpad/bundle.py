"""Read and serialize the project file registry without changing authored text."""

import re
import sys
from contextlib import suppress

import duckdb

from . import project_files, project_format
from .json_read import loads
from .node_names import Name, node_names
from .project_schema import require_structure
from .python_environment import manifest_settings
from .types import Files, Record
from .util import Problem, dumps


def files_to_bundle(files, *, check_structure=True):
    result: Record = {"templates": {}, "node_sql": {}, "components": {}, "python_helpers": {}}
    for spec in project_files.FILES:
        if not spec.pattern:
            result.setdefault(spec.section, None)
    errors = []
    for name, text in files.items():
        spec = project_files.matching(name)
        if spec is None:
            continue
        try:
            value = (
                spec.document.read(text) if spec.document else loads(text) if spec.merge == "json" else text
            )
        except ValueError as error:
            errors.append({"file": name, "message": f"Invalid JSON: {error}"})
            continue
        if spec.pattern:
            result[spec.section][spec.key(name)] = value
        else:
            result[spec.section] = value
    if errors:
        raise Problem("Cannot read declarative project files", 422, errors)
    project_format.migrate(result)
    if result["documentation"] is None:
        result["documentation"] = {}
    documentation = result["documentation"]
    if isinstance(documentation, dict) and "project" in documentation:
        raise Problem(
            'Move project documentation from documentation.json to README.md and remove the "project" key.',
            422,
        )
    if check_structure:
        require_structure(result)
    readme = result.pop("readme")
    if readme and isinstance(documentation, dict):
        documentation["project"] = readme
    return result


def default_pyproject(name):
    """A dependency-only project, suitable for uv sync without packaging the flow."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "untitled"
    return (
        f'[project]\nname = "duckpad-project-{slug}"\n'
        f'version = "0.1.0"\nreadme = "README.md"\nrequires-python = "=={sys.version_info.major}.{sys.version_info.minor}.*"\n'
        f'dependencies = ["duckdb=={duckdb.__version__}", "tzdata>=2025.2"]\n'
        "\n[tool.uv]\npackage = false\n" + manifest_settings()
    )


def bundle_to_files(bundle):
    bundle = {"documentation": {}, "templates": {}, "components": {}, **bundle}
    require_structure(bundle)
    result = {}
    for spec, path, _, value in project_files.entries(bundle):
        if spec.section == "documentation":
            value = {k: v for k, v in value.items() if k != "project"}
        elif spec.section == "flow":
            # A bundle holds the current format; its file says so for older and newer releases.
            project_format.version(value)
            value = {**value, "format": project_format.FORMAT}
        if spec.document:
            value = spec.document.write(value)
        elif spec.merge == "json":
            value = dumps(value)
        if not isinstance(value, str):
            raise Problem(f"{path} must contain text", 422)
        result[path] = value
    if "pyproject.toml" not in result:
        name = bundle["flow"].get("name")
        result["pyproject.toml"] = default_pyproject(name if isinstance(name, str) else "Untitled project")
    return result


# Integers beyond this magnitude have no exact double: JavaScript rounds them when it parses JSON.
EXACT_DOUBLES = 2**53


def keep_exact_integers(base: object, proposal: object) -> object:
    """A browser's edit of `base` with the exact integers that its JSON parser rounded.

    Wherever the proposal holds the double nearest to a large integer of the base, at the same
    place, the base's integer is kept: the browser could neither show nor type the difference.
    List entries with an `id`, such as nodes, are matched by it, other list entries by position.
    A rounded number of a list, whose entries shift when one is removed, is also matched with
    any integer of the base list.
    """
    if isinstance(proposal, dict):
        if not isinstance(base, dict):
            return proposal
        return {
            key: keep_exact_integers(base[key], value) if key in base else value
            for key, value in proposal.items()
        }
    if isinstance(proposal, list):
        if not isinstance(base, list):
            return proposal
        identified = {
            entry["id"]: entry
            for entry in base
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        }

        def kept(index: int, entry: object) -> object:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                return keep_exact_integers(identified.get(entry["id"]), entry)
            exact = keep_exact_integers(base[index] if index < len(base) else None, entry)
            if exact is not entry or isinstance(entry, dict | list):
                return exact
            return next((b for b in base if keep_exact_integers(b, entry) is not entry), entry)

        return [kept(index, entry) for index, entry in enumerate(proposal)]
    if (
        type(base) is int
        and abs(base) > EXACT_DOUBLES
        and isinstance(proposal, int | float)
        and not isinstance(proposal, bool)
        and proposal != base
    ):
        with suppress(OverflowError):
            if float(proposal) == float(base):
                return base
    return proposal


def file_node_names(*versions: Files) -> dict[str, Name]:
    """Prefer the current version, retaining names of nodes removed in other versions."""
    names = {}
    for files in versions:
        with suppress(Problem):
            names.update(node_names(files_to_bundle(files)))
    return names
