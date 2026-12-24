"""The project file registry: paths, bundle sections, merges and comparison entities."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .identifiers import ID
from .json_document import Document
from .node_code import template_path

VARIABLES = Document("variables.json", "a JSON object of variables")
EXTENSIONS = Document("extensions.json", "an object keyed by extension name")
VIEWS = Document("views.json", "an object of views by node output")
CHARTS = Document("charts.json", "an object of charts by node output")
SEMANTICS = Document("semantics.json", "an object of measures and relationships by node output")


@dataclass(frozen=True)
class FileType:
    path: str
    section: str
    entity: str
    merge: str = "text"
    pattern: str | None = None
    document: Document | None = None
    # A `named` file merges entry by entry. An entry at this depth, counted in keys below the file,
    # merges as one unit; without a depth, entries merge field by field.
    whole_entries: int | None = None

    def matches(self, path):
        return re.fullmatch(self.pattern, path) is not None if self.pattern else path == self.path

    def key(self, path):
        if self.section == "templates":
            return Path(path).name if path.endswith(".py") else Path(path).stem
        if self.section == "components":
            return Path(path).stem
        if self.section == "python_helpers":
            return path.removeprefix("modules/")
        return path

    def filename(self, key=None):
        if self.section == "templates":
            return template_path(key)
        if self.section == "components":
            return f"components/{key}.json"
        if self.section == "python_helpers":
            return f"modules/{key}"
        return key if self.pattern else self.path


FILES = (
    FileType("flow.json", "flow", "graph", "json"),
    FileType("documentation.json", "documentation", "documentation", "json"),
    FileType("README.md", "readme", "documentation"),
    FileType("pyproject.toml", "pyproject", "file"),
    FileType("uv.lock", "python_lock", "file", "generated"),
    FileType(VARIABLES.file, "variables", "variable", "declarations", document=VARIABLES),
    FileType(EXTENSIONS.file, "extensions", "file", "declarations", document=EXTENSIONS),
    FileType(VIEWS.file, "views", "view", "named", document=VIEWS),
    FileType(CHARTS.file, "charts", "chart", "named", document=CHARTS, whole_entries=2),
    FileType(SEMANTICS.file, "semantics", "semantics", "named", document=SEMANTICS, whole_entries=3),
    FileType("templates/*", "templates", "template", pattern=rf"templates/{ID}\.(?:sql|py)"),
    FileType("nodes/*", "node_sql", "node", pattern=rf"nodes/{ID}\.(?:sql|py)"),
    FileType("components/*.json", "components", "graph", "json", rf"components/{ID}\.json"),
    FileType("components/*/*", "node_sql", "node", pattern=rf"components/{ID}/{ID}\.(?:sql|py)"),
    FileType(
        "modules/**/*.py", "python_helpers", "file", pattern=r"modules/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py"
    ),
)
ROOT_FILES = tuple(spec.path for spec in FILES if not spec.pattern)
# Documents keyed by node output, such as views.json and semantics.json.
NAMED = tuple(spec for spec in FILES if spec.merge == "named")


def matching(path):
    return next((spec for spec in FILES if spec.matches(path)), None)


def is_declarative(path):
    return matching(path) is not None


def _names(folder):
    """A folder's sorted entries as (name, folder, link), following a link to the folder itself."""
    try:
        with os.scandir(folder) as found:
            return sorted((entry.name, entry.is_dir(), entry.is_symlink()) for entry in found)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _modules(root, folder="modules"):
    """Paths under modules/, without entering linked folders, like a recursive glob."""
    for name, directory, link in _names(f"{root}/{folder}"):
        if not directory:
            yield f"{folder}/{name}"
        elif not link:
            yield from _modules(root, f"{folder}/{name}")


def _candidates(root, spec):
    """The paths a pattern of the registry can match under a project folder."""
    if spec.path == "modules/**/*.py":
        return _modules(root)
    folder, _, rest = spec.path.partition("/")
    entries = _names(f"{root}/{folder}")
    if rest != "*/*":
        return (f"{folder}/{name}" for name, _, _ in entries)
    return (
        f"{folder}/{name}/{inner}"
        for name, directory, _ in entries
        if directory
        for inner, _, _ in _names(f"{root}/{folder}/{name}")
    )


def definition_names(path):
    """The files a project folder can hold, relative to it: root files, then each pattern's matches.

    The watcher lists every worktree several times a second, so folders are scanned directly.
    """
    root = os.fspath(path)
    names = list(ROOT_FILES)
    for spec in FILES:
        if spec.pattern:
            names.extend(name for name in _candidates(root, spec) if spec.matches(name))
    return names


def entries(bundle):
    """Present values with their file descriptor and exact path, in registry order."""
    for spec in FILES:
        if spec.pattern:
            for key, value in sorted(bundle.get(spec.section, {}).items()):
                path = spec.filename(key)
                if spec.matches(path):
                    yield spec, path, key, value
        elif spec.section == "readme":
            yield spec, spec.path, None, bundle.get("documentation", {}).get("project") or ""
        elif bundle.get(spec.section) is not None:
            yield spec, spec.path, None, bundle[spec.section]
