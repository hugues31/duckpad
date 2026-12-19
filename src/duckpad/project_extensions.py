"""Portable project requirements and strictly local extension activation.

Only instance administrators install binaries. Project editors select an origin and
enable a capability; neither resolving nor loading a requirement installs anything.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import duckdb

from .extensions import SOURCES, runtime
from .json_document import unknown_field
from .json_read import loads
from .project_files import EXTENSIONS as DOCUMENT
from .util import Problem, qi

FILE = DOCUMENT.file
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Execution sessions load only built-in, project and connector extensions: DuckDB never
# loads or downloads one on demand, so a project behaves the same in every execution mode.
EXPLICIT_LOADING = {"autoload_known_extensions": False, "autoinstall_known_extensions": False}
# DuckDB's error for a function, copy format or type that a known, unloaded extension provides,
# followed by INSTALL/LOAD advice that does not apply to Duckpad sessions.
MISSING = re.compile(r"(is not in the catalog, but it exists in the (\w+) extension\.).*", re.DOTALL)
# The same errors, read once here so that clients act on a code rather than on DuckDB's text.
NAMED_MISSING = re.compile(
    r'with name "?([^"\s]+)"? is not in the catalog, but it exists in the (\w+) extension\.'
)
UNKNOWN_FUNCTION = re.compile(r'\bFunction with name "?([^"\s]+?)"? does not exist\b')


read = DOCUMENT.read
write = DOCUMENT.write


def declarations(value):
    value = DOCUMENT.declarations(value)
    for name, item in value.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Problem("Extension names must contain lowercase letters, digits and underscores", 422)
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("source"), str)
            or item.get("source") not in SOURCES
            or type(item.get("enabled")) is not bool
        ):
            raise Problem(
                f"Extension {name} needs a core, community or unsigned source and enabled boolean", 422
            )
    return value


def enabled(value):
    return [
        {"name": name, "source": item["source"]}
        for name, item in sorted(declarations(value).items())
        if item["enabled"]
    ]


def problems(bundle):
    return DOCUMENT.problems(declarations, bundle.get("extensions"))


def field_warnings(bundle):
    """Unknown fields of extension requirements, which saves keep as written and runs ignore."""
    try:
        value = declarations(bundle.get("extensions"))
    except Problem:
        return []
    return [
        unknown_field(DOCUMENT.file, f"extension {name}", field)
        for name, item in sorted(value.items())
        for field in sorted(item.keys() - {"source", "enabled"})
    ]


def explain_missing(message: str) -> str:
    """Name the project extension to enable when a node uses a capability of an unloaded extension."""
    return MISSING.sub(
        lambda match: (
            f"{match[1]}\nEnable the {match[2]} extension in the Project settings → Extensions section; "
            "an instance administrator may need to import it first."
        ),
        message,
        count=1,
    )


def catalog_error(message: str):
    """The code of DuckDB's error for a function, format or type that no loaded extension provides:
    `missing_extension` names the known extension, `unknown_function` may come from any other."""
    if found := NAMED_MISSING.search(message):
        return {"code": "missing_extension", "extension": found[2], "name": found[1]}
    if found := UNKNOWN_FUNCTION.search(message):
        return {"code": "unknown_function", "function": found[1]}
    return None


def installed(db):
    result = db.execute(
        "SELECT extension_name, install_mode, installed_from FROM duckdb_extensions() WHERE installed"
    )
    return result.fetchall()


def resolve(requirement, imports, available, allow_unsigned, directory):
    """Return a local LOAD statement or actionable unavailability; never contact a catalog."""
    name, source = requirement["name"], requirement["source"]
    declarations({name: {"source": source, "enabled": True}})
    if source == "unsigned" and not allow_unsigned:
        return {
            "status": "policy",
            "message": "Unsigned extensions are disabled. Ask an instance administrator to review the trust policy.",
        }
    entry = imports.get(name)
    if entry and entry["source"] == source:
        version, platform = runtime()
        if (entry["version"], entry["platform"]) != (version, platform):
            return {
                "status": "incompatible",
                "message": f"Import {name} for this server's DuckDB {version} / {platform} in Instance settings → Extensions.",
            }
        binary = (
            Path(directory)
            / version
            / platform
            / "repositories"
            / entry["repository"]
            / (name + ".duckdb_extension")
        )
        if binary.is_file():
            return {"status": "ready", "sql": f"LOAD {qi(name)} FROM {qi(entry['repository'])}"}
    for installed_name, mode, origin in available:
        if installed_name != name:
            continue
        if source == "core" and mode == "STATICALLY_LINKED":
            return {"status": "ready", "sql": f"LOAD {qi(name)}"}
        if source != "unsigned" and origin == source:
            return {"status": "ready", "sql": f"LOAD {qi(name)} FROM {qi(source)}"}
    return {
        "status": "missing",
        "message": f"Import {name} from {source} in Instance settings → Extensions. An instance administrator must install a compatible binary first.",
    }


def load(db, requirements, imports, allow_unsigned):
    if not requirements:
        return
    available = installed(db)
    directory = db.execute("SELECT current_setting('extension_directory')").fetchone()[0]
    for requirement in requirements:
        result = resolve(requirement, imports, available, allow_unsigned, directory)
        if result["status"] != "ready":
            raise Problem(result["message"], 422)
        try:
            db.execute(result["sql"])
        except duckdb.Error as error:
            raise Problem(
                f"Cannot load project extension {requirement['name']} ({requirement['source']}): {error}. "
                "Ask an instance administrator to check its binary, dependencies and signature in Instance settings → Extensions.",
                422,
            ) from None


def check(config, requirements, imports):
    """Probe native code in a disposable process, containing a bad binary's crash."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "duckpad.project_extensions"],
            input=json.dumps({"config": config, "requirements": requirements, "imports": imports}),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Problem(
            "Extension loading timed out. Ask an instance administrator to check the binary and its dependencies.",
            422,
        ) from None
    if result.returncode:
        detail = (
            result.stderr.strip()
            if result.returncode == 1
            else f"The extension process exited with code {result.returncode}. Check the server CPU and native dependencies."
        )
        raise Problem(
            "Extension loading failed: " + detail.replace(config["extension_directory"], "<extensions>"), 422
        )


# Built-in readers whose function comes from an extension, which their new nodes enable.
READER_EXTENSIONS = {"load_xlsx": "excel", "load_delta": "delta"}


def activate_file_readers(base, proposal):
    """New XLSX and Delta readers request their extension in the same save as their node.

    A later explicit disable remains possible, and malformed extension files stay editable.
    """

    def readers(files):
        found = set()
        for path, text in files.items():
            if path != "flow.json" and not re.fullmatch(r"components/[^/]+\.json", path):
                continue
            try:
                graph = loads(text)
            except ValueError:
                continue
            if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
                continue
            for node in graph["nodes"]:
                if not isinstance(node, dict):
                    continue
                kind = node.get("preset") or node.get("template") or node.get("origin")
                # A malformed reference, such as a list, stays editable: it names no reader.
                extension = READER_EXTENSIONS.get(kind) if isinstance(kind, str) else None
                if extension and isinstance(node.get("id"), str):
                    found.add((path, node["id"], extension))
        return found

    # Unchanged files hold the same readers on both sides: only edited graphs are parsed.
    changed = {path: text for path, text in proposal.items() if base.get(path) != text}
    added = readers(changed) - readers({path: base[path] for path in changed if path in base})
    if not added:
        return proposal
    extensions = read(proposal.get(FILE))
    if isinstance(extensions, str):
        return proposal
    extensions = dict(extensions or {})
    missing = []
    for name in sorted({extension for _, _, extension in added}):
        current = extensions.get(name)
        if current is not None and not isinstance(current, dict):
            return proposal
        if not (current and current.get("enabled") is True):
            missing.append(name)
            extensions[name] = {**(current or {"source": "core"}), "enabled": True}
    return {**proposal, FILE: write(extensions)} if missing else proposal


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    try:
        with duckdb.connect(config={**payload["config"], "threads": 1, **EXPLICIT_LOADING}) as database:
            load(
                database,
                payload["requirements"],
                payload["imports"],
                payload["config"]["allow_unsigned_extensions"],
            )
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
