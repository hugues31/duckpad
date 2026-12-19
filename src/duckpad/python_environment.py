"""Immutable project interpreters with a locked, operator-owned DuckDB runtime."""

import base64
import contextlib
import copy
import csv
import hashlib
import importlib.metadata
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from contextvars import ContextVar
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

import _duckdb
import duckdb
from filelock import FileLock, Timeout

from .paths import InstancePaths
from .python_progress import LOG_LIMIT, Preparation, clean_output, environment_status
from .python_sdk import MIN_SDK_CONTRACT, SDK_CONTRACT
from .util import Problem, atomic_write, digest

logger = logging.getLogger(__name__)

# The worker's modules, copied as one set under duckpad/_runtime in each project environment,
# so their relative imports keep working and node code finds them outside the public SDK.
MODULES = (
    "python_sdk.py",
    "python_contract.py",
    "sql_worker.py",
    "worker_bootstrap.py",
    "worker_policy.py",
    "worker_connections.py",
    "native.py",
    "types.py",
    "util.py",
    "extensions.py",
    "project_extensions.py",
    "project_files.py",
    "identifiers.py",
    "json_document.py",
    "json_read.py",
    "node_code.py",
    "python_execution.py",
    "partition_filters.py",
    "value_types.py",
)


PREPARATION_CANCEL = ContextVar("preparation_cancel", default=None)


@contextlib.contextmanager
def preparation_cancellation(event):
    """Scope cancellation to this run's preparation, including nested environment setup."""
    token = PREPARATION_CANCEL.set(event)
    try:
        yield
    finally:
        PREPARATION_CANCEL.reset(token)


def canceled():
    event = PREPARATION_CANCEL.get()
    return event is not None and event.is_set()


def check_canceled():
    if canceled():
        raise Problem("Execution canceled", 409)


@contextlib.contextmanager
def preparation_lock(path):
    lock = FileLock(str(path))
    while True:
        check_canceled()
        try:
            lock.acquire(timeout=0.2)
            break
        except Timeout:
            continue
    try:
        check_canceled()
        yield
    finally:
        lock.release()


def runtime_tag():
    distribution = importlib.metadata.distribution("duckdb")
    wheel = distribution.read_text("WHEEL") or ""
    tag = next(line.split(": ", 1)[1] for line in wheel.splitlines() if line.startswith("Tag: "))
    return f"duckdb-{duckdb.__version__}-{tag}.whl"


def python_requirement():
    """The `requires-python` of every project on this server: its own interpreter's version."""
    return f"=={sys.version_info.major}.{sys.version_info.minor}.*"


def runtime_source():
    """Where the runtime wheel sits in a scratch project directory."""
    return f".duckpad-runtime/{runtime_tag()}"


def sdk_package():
    """The `duckpad/__init__.py` of project environments: the installed package's names and version.

    It re-exports the worker's copy of the SDK, so the classes node code subclasses are the ones
    the worker checks.
    """
    from . import __all__ as names
    from . import __version__

    return (
        '"""Duckpad\'s Python SDK. The execution worker\'s own modules are private, under _runtime."""\n\n'
        f"from ._runtime.python_sdk import {', '.join(names)}\n\n"
        f"__version__ = {__version__!r}\n"
        f"__all__ = {names!r}\n"
    )


@cache
def runtime_signature():
    root = Path(__file__).parent
    return digest(
        [
            SDK_CONTRACT,
            sys.version,
            duckdb.__version__,
            hashlib.sha256(Path(_duckdb.__file__).read_bytes()).hexdigest(),
            sdk_package(),
            [(name, (root / name).read_text()) for name in MODULES],
        ]
    )


def runtime_wheel(directory):
    """Reuse an operator wheel, or package the already installed operator binary unchanged."""
    directory = directory / runtime_signature()[:16]
    target = directory / runtime_tag()
    if target.exists():
        return target
    directory.mkdir(parents=True, exist_ok=True)
    supplied = os.environ.get("DUCKPAD_RUNTIME_WHEEL")
    if supplied:
        if Path(supplied).name != target.name:
            raise Problem("DUCKPAD_RUNTIME_WHEEL must match the server's DuckDB version and ABI", 503)
        with zipfile.ZipFile(supplied) as archive:
            binary = Path(_duckdb.__file__).name
            if (
                binary not in archive.namelist()
                or hashlib.sha256(archive.read(binary)).digest()
                != hashlib.sha256(Path(_duckdb.__file__).read_bytes()).digest()
            ):
                raise Problem("DUCKPAD_RUNTIME_WHEEL must contain the exact installed DuckDB binary", 503)
        shutil.copyfile(supplied, target)
        return target
    distribution = importlib.metadata.distribution("duckdb")
    records = []
    record_name = None
    with zipfile.ZipFile(target.with_suffix(".tmp"), "w", zipfile.ZIP_DEFLATED) as archive:
        for item in sorted(distribution.files or []):
            name = str(item).replace("\\", "/")
            if name.endswith(".dist-info/RECORD"):
                record_name = name
                continue
            if (
                name.startswith("../")
                or "__pycache__" in name
                or name.endswith((".pyc", "/INSTALLER", "/direct_url.json"))
            ):
                continue
            data = Path(str(distribution.locate_file(item))).read_bytes()
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
            checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            records.append((name, "sha256=" + checksum, len(data)))
        if record_name is None:
            raise Problem("The server DuckDB installation has no wheel RECORD", 503)
        output = io.StringIO()
        csv.writer(output).writerows([*records, (record_name, "", "")])
        archive.writestr(zipfile.ZipInfo(record_name, (2020, 1, 1, 0, 0, 0)), output.getvalue())
    target.with_suffix(".tmp").replace(target)
    return target


def requirement_name(dependency):
    """The normalized distribution name a requirement string starts with."""
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", dependency)
    return re.sub(r"[-_.]+", "-", match[1]).lower() if match else dependency


def supported_contracts():
    if MIN_SDK_CONTRACT == SDK_CONTRACT:
        return f"SDK contract {SDK_CONTRACT}"
    return f"SDK contracts {MIN_SDK_CONTRACT} to {SDK_CONTRACT}"


def check_sdk_contract(contract):
    """Accept projects written for any SDK contract this server still runs."""
    if isinstance(contract, bool) or not isinstance(contract, int):
        raise Problem(
            "Set tool.duckpad.sdk-contract in the project manifest to the SDK contract its code uses; "
            f"this server supports {supported_contracts()}",
            422,
        )
    if contract > SDK_CONTRACT:
        raise Problem(
            f"This project needs a newer Duckpad: it uses SDK contract {contract}, "
            f"this server supports {supported_contracts()}.",
            422,
        )
    if contract < MIN_SDK_CONTRACT:
        raise Problem(
            f"This project uses SDK contract {contract}, which this server no longer runs: "
            f"it supports {supported_contracts()}.",
            422,
        )


def validate_manifest(text):
    """The project's own dependencies; the server supplies Python, DuckDB and the package index."""
    try:
        manifest = tomllib.loads(text)
    except (ValueError, TypeError) as error:
        raise Problem(f"Invalid Python project manifest: {error}", 422) from None
    check_sdk_contract(manifest.get("tool", {}).get("duckpad", {}).get("sdk-contract"))
    project = manifest.get("project", {})
    if "requires-python" in project:
        raise Problem(
            "The server supplies the Python version: remove requires-python from the project manifest",
            422,
        )
    dependencies = project.get("dependencies", [])
    uv = manifest.get("tool", {}).get("uv", {})
    if uv.get("package") is not False or "build-system" in manifest:
        raise Problem("Python flows must set tool.uv.package=false and must not declare a build system", 422)
    if "sources" in uv:
        raise Problem(
            "The server supplies DuckDB and the operator's index every other package: "
            "remove [tool.uv.sources] from the project manifest",
            422,
        )
    if set(uv) - {"package"}:
        raise Problem(
            "Only tool.uv.package is allowed; indexes and cache settings belong to the operator", 422
        )
    if project.get("dynamic"):
        raise Problem("Python project dependency declarations must be static", 422)
    tables = [project.get("optional-dependencies", {}), manifest.get("dependency-groups", {})]
    if not all(isinstance(table, dict) for table in tables):
        raise Problem("Optional dependencies and dependency groups must be tables of lists", 422)
    lists = [dependencies, *(items for table in tables for items in table.values())]
    for items in lists:
        if not isinstance(items, list):
            raise Problem("Python dependencies must be lists", 422)
        for dependency in items:
            if isinstance(dependency, dict) and set(dependency) == {"include-group"}:
                continue
            if (
                not isinstance(dependency, str)
                or "@" in dependency
                or "://" in dependency
                or "\\" in dependency
            ):
                raise Problem(
                    "Direct dependency URLs and local paths are unsupported; use the operator package index",
                    422,
                )
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*\s*(?:\[|[<>=!~;]|$)", dependency):
                raise Problem("Dependencies must be named packages from the operator package index", 422)
            name = requirement_name(dependency)
            if name == "duckpad":
                raise Problem(
                    "Remove the Duckpad server dependency: the server supplies the lightweight SDK", 422
                )
            if name == "duckdb":
                raise Problem("The server supplies DuckDB: remove duckdb from the project dependencies", 422)
    return manifest


def toml_value(value):
    """TOML for the text, numbers, flags, lists and tables of a validated manifest.

    JSON writes them the same way, except DEL, which TOML strings must escape.
    """
    if isinstance(value, dict):
        return "{" + ", ".join(f"{toml_value(key)} = {toml_value(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, str | int):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    raise Problem(f"Invalid Python project manifest: unsupported value {value!r}", 422)


def effective_manifest(manifest):
    """The manifest uv resolves and installs on this server: the project's dependencies, with the
    Python version, DuckDB pin and runtime wheel the server supplies. uv reads nothing else of it."""
    project = manifest.get("project", {})
    effective = {
        "project": {
            **{key: project[key] for key in ("name", "version", "optional-dependencies") if key in project},
            "requires-python": python_requirement(),
            "dependencies": [*project.get("dependencies", []), f"duckdb=={duckdb.__version__}"],
        },
        **({"dependency-groups": manifest["dependency-groups"]} if "dependency-groups" in manifest else {}),
        "tool": {"uv": {"package": False, "sources": {"duckdb": {"path": runtime_source()}}}},
    }
    return "".join(f"{toml_value(key)} = {toml_value(value)}\n" for key, value in effective.items())


# The DuckDB requirement earlier releases generated, as a requirement or as the TOML string holding it.
DUCKDB_PIN = r"\s*duckdb\s*==\s*[\w.!+*-]+\s*"
HEADER = re.compile(r"\s*(\[\[?)\s*([^\[\]]+?)\s*\]\]?\s*(?:#.*)?\s*")


def manifest_lines(text):
    """Each line of a manifest with its table, None for arrays of tables, and whether it is a header."""
    table, result = "", []
    for line in text.splitlines(keepends=True):
        header = HEADER.fullmatch(line)
        if header:
            table = re.sub(r"\s*\.\s*", ".", header[2]) if header[1] == "[" else None
        result.append((table, bool(header), line))
    return result


def key_line(line):
    return bool(line.strip()) and not line.lstrip().startswith("#")


def without_empty_tables(lines, names):
    """Remove the named tables that have no key left, with the blank lines that set them apart.

    Comments right above the next header stay with it.
    """
    for name in names:
        start = next((i for i, (table, header, _) in enumerate(lines) if header and table == name), None)
        if start is None:
            continue
        end = start + 1
        while end < len(lines) and not lines[end][1] and not key_line(lines[end][2]):
            end += 1
        if end < len(lines) and not lines[end][1]:
            continue
        while end < len(lines) and end - 1 > start and lines[end - 1][2].lstrip().startswith("#"):
            end -= 1
        while (
            start > 0 and not lines[start - 1][2].strip() and (end == len(lines) or not lines[end][2].strip())
        ):
            start -= 1
        lines = lines[:start] + lines[end:]
    return lines


def remove_python_requirement(text):
    requirement = re.compile(r"\s*requires-python\s*=\s*(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:#.*)?\s*")
    return "".join(
        line
        for table, header, line in manifest_lines(text)
        if header or table != "project" or not requirement.fullmatch(line)
    )


def remove_duckdb_requirement(text):
    start = end = None
    offset = 0
    for table, header, line in manifest_lines(text):
        if start is None and table == "project" and re.match(r"\s*dependencies\s*=\s*\[", line):
            start = offset
        elif start is not None and header:
            end = offset
            break
        offset += len(line)
    if start is None:
        return text
    match = re.compile(r"([\"'])" + DUCKDB_PIN + r"\1", re.IGNORECASE).search(text, start, end or len(text))
    if not match:
        return text
    first, last = match.span()
    line_start = text.rfind("\n", 0, first) + 1
    line_end = text.find("\n", last) + 1 or len(text)
    if not text[line_start:first].strip() and re.fullmatch(r"\s*,?\s*(?:#.*)?\s*", text[last:line_end]):
        # The requirement has a line of its own.
        return text[:line_start] + text[line_end:]
    following = re.match(r"\s*,[ \t]*", text[last:line_end])
    if following:
        return text[:first] + text[last + following.end() :]
    # The last requirement takes the comma before it.
    preceding = re.search(r",\s*$", text[start:first])
    return text[: start + preceding.start()] + text[last:] if preceding else text[:first] + text[last:]


def remove_duckdb_source(text):
    entry = re.compile(r"\s*duckdb\s*=\s*\{[^{}\n]*\}\s*(?:#.*)?\s*")
    inline = re.compile(r"\s*sources\s*=\s*\{\s*duckdb\s*=\s*\{[^{}\n]*\}\s*\}\s*(?:#.*)?\s*")
    lines = [
        (table, header, line)
        for table, header, line in manifest_lines(text)
        if header
        or not (
            (table == "tool.uv.sources" and entry.fullmatch(line))
            or (table == "tool.uv" and inline.fullmatch(line))
            or (table == "tool.uv.sources.duckdb" and key_line(line))
        )
    ]
    return "".join(
        line for _, _, line in without_empty_tables(lines, ("tool.uv.sources.duckdb", "tool.uv.sources"))
    )


def nested_table(document, *keys):
    for key in keys:
        document = document.get(key) if isinstance(document, dict) else None
    return document if isinstance(document, dict) else None


def drop_python_requirement(manifest):
    project = nested_table(manifest, "project")
    return project is not None and project.pop("requires-python", None) is not None


def drop_duckdb_requirement(manifest):
    project = nested_table(manifest, "project")
    dependencies = project.get("dependencies") if project else None
    if not isinstance(dependencies, list):
        return False
    project["dependencies"] = [
        item
        for item in dependencies
        if not (isinstance(item, str) and re.fullmatch(DUCKDB_PIN, item, re.IGNORECASE))
    ]
    return len(project["dependencies"]) < len(dependencies)


def drop_duckdb_source(manifest):
    uv = nested_table(manifest, "tool", "uv")
    sources = nested_table(uv, "sources")
    if uv is None or sources is None or "duckdb" not in sources:
        return False
    del sources["duckdb"]
    if not sources:
        del uv["sources"]
    return True


# Each runtime fact earlier releases committed: how to remove it from the text, and from its data.
MIGRATIONS = (
    (remove_python_requirement, drop_python_requirement),
    (remove_duckdb_requirement, drop_duckdb_requirement),
    (remove_duckdb_source, drop_duckdb_source),
)


def migrate_manifest(text: str) -> str:
    """A manifest from an earlier release without the runtime facts the server now supplies.

    `requires-python`, the `duckdb==` requirement and the `[tool.uv.sources]` DuckDB entry go;
    every other line, comment and format stays. Each removal is kept only when the result reads as
    the same manifest without that fact: another shape keeps it, for validation to report.
    """
    try:
        manifest = tomllib.loads(text)
    except ValueError:
        return text
    for remove, drop in MIGRATIONS:
        expected = copy.deepcopy(manifest)
        if not drop(expected):
            continue
        candidate = remove(text)
        with contextlib.suppress(ValueError):
            if tomllib.loads(candidate) == expected:
                text, manifest = candidate, expected
    return text


# Operator settings uv may need: locale, temporary space, certificates, proxies and indexes.
UV_ENVIRONMENT = {
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "LANG",
    "LC_ALL",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "SYSTEMDRIVE",
    "XDG_CONFIG_HOME",
    "XDG_CONFIG_DIRS",
    "TEMP",
    "TMP",
    "UV_DEFAULT_INDEX",
    "UV_EXTRA_INDEX_URL",
    "UV_FIND_LINKS",
    "UV_CACHE_DIR",
    "UV_OFFLINE",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
}


PYPI = "https://pypi.org/simple"
PYPI_FILES = "files.pythonhosted.org"


def operator_config_paths():
    """Discover user and first system uv.toml, in uv's precedence order."""
    if sys.platform == "win32":
        user = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        drive = os.environ.get("SYSTEMDRIVE")
        system = [Path(drive + "\\") / "ProgramData" / "uv" / "uv.toml"] if drive else []
    else:
        user = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        if not user.is_absolute():
            user = Path.home() / ".config"
        directories = (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":")
        system = [Path(directory) / "uv" / "uv.toml" for directory in directories if directory]
        system.append(Path("/etc/uv/uv.toml"))
    first = next((path for path in system if path.is_file()), None)
    return [user / "uv" / "uv.toml", *([first] if first else [])]


def operator_config():
    """Merge operator files: user scalars win, and user arrays precede system arrays."""
    settings = {}
    for path in reversed(operator_config_paths()):
        try:
            with path.open("rb") as stream:
                values = tomllib.load(stream)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            raise Problem(
                "Cannot read operator uv.toml; check its permissions and TOML syntax", 503
            ) from None
        for key, value in values.items():
            settings[key] = value + settings.get(key, []) if isinstance(value, list) else value
    return settings


def operator_sources():
    """Package sources the operator configured; PyPI unless a default index replaces it."""
    names = ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_INDEX", "UV_EXTRA_INDEX_URL", "UV_FIND_LINKS")
    entries = [e for name in names for e in re.split(r"[\s,]+", os.environ.get(name, "")) if e]
    # Named indexes are written `name=url`.
    entries = [re.sub(r"^[\w.-]+=(?=\S)", "", entry) for entry in entries]
    config = operator_config()
    indexes = config.get("index", [])
    entries += [*config.get("extra-index-url", []), *config.get("find-links", [])]
    entries += [index["url"] for index in indexes if "url" in index]
    if config.get("index-url"):
        entries.append(config["index-url"])
    # uv.lock records index URLs without their credentials.
    sources = {re.sub(r"^(\w[\w+.-]*://)[^/@\s]*@", r"\1", entry).rstrip("/") for entry in entries}
    if not (
        os.environ.get("UV_DEFAULT_INDEX")
        or os.environ.get("UV_INDEX_URL")
        or config.get("index-url")
        or any(index.get("default") for index in indexes)
    ):
        sources.add(PYPI)
    return sources


def served(registry, item):
    """Whether a locked file comes from its registry: same host, or inside a find-links directory."""
    if "://" in registry:
        # PyPI's file host also serves mirrors that keep upstream links.
        return urlsplit(item.get("url", "")).netloc in (urlsplit(registry).netloc, PYPI_FILES)
    return "path" in item and Path(registry, item["path"]).resolve().is_relative_to(Path(registry).resolve())


# Where a lock resolved on any Duckpad server takes DuckDB from: its runtime wheel.
RUNTIME_SOURCES = re.compile(r"\.duckpad-runtime/duckdb-[^/\\]+\.whl")


def check_lock_sources(text):
    """Reject a uv.lock whose packages come from outside a runtime wheel and operator indexes.

    A lock resolved on another server names that server's wheel: preparation resolves it again
    for this one, and uv refuses to install any other wheel than the one beside the manifest.
    """
    try:
        packages = tomllib.loads(text).get("package", [])
    except (ValueError, TypeError):
        raise Problem("uv.lock is not a valid lock file", 422) from None
    allowed = operator_sources()
    for package in packages:
        name, source = package.get("name"), package.get("source", {})
        if source == {"virtual": "."} or (
            name == "duckdb" and set(source) == {"path"} and RUNTIME_SOURCES.fullmatch(str(source["path"]))
        ):
            continue
        registry = str(source.get("registry", "")).rstrip("/")
        files = [item for item in [package.get("sdist"), *package.get("wheels", [])] if item]
        if registry in allowed and all(served(registry, item) for item in files):
            continue
        raise Problem(
            f"uv.lock takes {name} from a source the server does not use; "
            "regenerate the lock on an editable branch with the operator's package index",
            422,
        )


def uv_executable():
    """The uv installed with Duckpad, even when its environment is not on PATH."""
    try:
        from uv import find_uv_bin

        return find_uv_bin()
    except (ImportError, FileNotFoundError):
        return shutil.which("uv")


SETUP_TIMEOUT = "DUCKPAD_PYTHON_SETUP_TIMEOUT_SECONDS"


def setup_timeout():
    """The operator's limit, in seconds, for each uv command that resolves or installs dependencies.

    The server checks it at startup, so a misspelled value never surfaces in the middle of a run.
    """
    configured = os.environ.get(SETUP_TIMEOUT, "").strip()
    if not configured:
        return 900
    if re.fullmatch(r"[0-9]+", configured) and int(configured) > 0:
        return int(configured)
    raise Problem(f"{SETUP_TIMEOUT} must be a positive whole number of seconds", 500)


def command(arguments, directory, *, allow_builds=False, progress=None):
    check_canceled()
    timeout = setup_timeout()
    executable = uv_executable()
    if not executable:
        raise Problem("Python environment setup requires the uv executable on the server", 503)
    environment = {
        k: v
        for k, v in os.environ.items()
        # UV_INDEX also covers named indexes and their UV_INDEX_<NAME>_USERNAME/PASSWORD.
        if k.upper() in UV_ENVIRONMENT or k.startswith("UV_INDEX")
    }
    environment.update(UV_PYTHON_DOWNLOADS="never", UV_LINK_MODE="copy", UV_NO_PROGRESS="1", NO_COLOR="1")
    options = [] if allow_builds else ["--no-build"]
    # Separate file handles avoid pipe deadlocks and keep only a bounded tail in memory.
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / "uv.log"
        with (
            output.open("wb") as writer,
            output.open("rb") as reader,
            subprocess.Popen(
                [executable, *arguments, *options],
                cwd=directory,
                env=environment,
                stdout=writer,
                stderr=subprocess.STDOUT,
            ) as process,
        ):
            deadline = time.monotonic() + timeout
            previous = None
            detail = ""
            try:
                while True:
                    check_canceled()
                    timed_out = process.poll() is None and time.monotonic() >= deadline
                    if timed_out:
                        process.kill()
                        process.wait()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=0.2)
                    size = reader.seek(0, os.SEEK_END)
                    reader.seek(max(0, size - LOG_LIMIT * 2))
                    raw = reader.read(LOG_LIMIT * 2).decode("utf-8", errors="replace")
                    if size > LOG_LIMIT * 2:
                        # Do not expose fragments of a credential at the truncation boundary.
                        raw = raw.partition("\n")[2]
                    detail = clean_output(raw, directory)[-LOG_LIMIT:]
                    if progress and detail != previous:
                        progress.output(detail, truncated=size > LOG_LIMIT)
                        previous = detail
                    if timed_out:
                        raise Problem(
                            f"Python environment preparation timed out after {timeout} seconds; "
                            f"the operator can allow more time with {SETUP_TIMEOUT}",
                            503,
                        )
                    if process.returncode is not None:
                        break
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            if process.returncode:
                raise Problem(
                    "Python environment preparation failed (DuckDB is pinned to the server runtime):\n"
                    + detail,
                    422,
                )


def lock_files(files, home, *, read_only=False, allow_builds=False, worktree=None):
    """The lock this server runs `files` with, and whether it adapts the committed lock to this
    server's runtime: a run uses such a lock without committing it."""
    from .project_format import files_version

    if files_version(files) == 0 and "pyproject.toml" in files:
        # Files of an earlier release, such as a tag, keep their manifest: read it migrated.
        files = {**files, "pyproject.toml": migrate_manifest(files["pyproject.toml"])}
    progress = Preparation(home, worktree, "resolving", start=False)
    try:
        locked = cached_lock(files, home, read_only=read_only, allow_builds=allow_builds, progress=progress)
        if not progress.active and worktree and environment_status(home, worktree)["state"] == "error":
            progress.step("cached")
        progress.finish("locked")
        return locked
    except Exception as error:
        if canceled():
            progress.cancel()
        else:
            progress.finish("error", error)
        raise


def cached_lock(files, home, *, read_only=False, allow_builds=False, progress=None):
    validate_manifest(files["pyproject.toml"])
    root = InstancePaths(home).python_cache / "locks"
    root.mkdir(parents=True, exist_ok=True)

    def key(lock):
        return digest(
            [files["pyproject.toml"], lock, runtime_signature(), allow_builds, sorted(operator_sources())]
        )

    committed = files.get("uv.lock")
    cached = root / (key(committed) + ".json")
    if progress and not cached.exists():
        progress.start()
    with preparation_lock(cached.with_suffix(".lock")):
        if cached.exists():
            entry = json.loads(cached.read_text())
            # A tag runs its own lock or that lock adapted to this runtime, never a new resolution.
            if not read_only or entry["lock"] == committed or entry["adapted"]:
                return entry["lock"], entry["adapted"]
        locked, adapted = resolve_lock(
            files, home, read_only=read_only, allow_builds=allow_builds, progress=progress
        )
        atomic_write(cached, json.dumps({"lock": locked, "adapted": adapted}))
        atomic_write(root / (key(locked) + ".json"), json.dumps({"lock": locked, "adapted": False}))
        return locked, adapted


def resolved_here(lock, wheel):
    """Whether a parsed lock was resolved for this server's Python version and DuckDB wheel.

    The wheel is compared byte for byte: a build for another CPU keeps the same name.
    """
    checksum = "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()
    runtime = [
        (
            package.get("version"),
            package.get("source"),
            [item.get("hash") for item in package.get("wheels", [])],
        )
        for package in lock.get("package", [])
        if package.get("name") == "duckdb"
    ]
    return lock.get("requires-python") == python_requirement() and runtime == [
        (duckdb.__version__, {"path": runtime_source()}, [checksum])
    ]


def write_project(directory, manifest, wheel):
    """The scratch project uv works in: the effective manifest beside the runtime wheel."""
    (directory / "pyproject.toml").write_bytes(effective_manifest(manifest).encode("utf-8"))
    (directory / ".duckpad-runtime").mkdir()
    shutil.copyfile(wheel, directory / ".duckpad-runtime" / wheel.name)


def resolve_lock(files, home, *, read_only=False, allow_builds=False, progress=None):
    """Resolve in scratch space; tagged worktrees are never written.

    Returns the lock and whether it adapts a lock resolved for another runtime. uv then keeps that
    lock's versions wherever this server's Python and DuckDB allow, on a tag too; otherwise a tag
    must already hold the lock of its manifest.
    """
    manifest = validate_manifest(files["pyproject.toml"])
    root = InstancePaths(home).python_cache
    root.mkdir(parents=True, exist_ok=True)
    if progress:
        progress.step("runtime")
    with preparation_lock(root / "runtime.lock"):
        wheel = runtime_wheel(root / "wheels")
    previous = files.get("uv.lock")
    if previous and "<<<<<<<" in previous:
        previous = None
    if previous:
        try:
            check_lock_sources(previous)
        except Problem:
            if read_only:
                raise
            # Like a conflicted lock, a foreign one is resolved again from the manifest.
            previous = None
    if read_only and not previous:
        raise Problem(
            "This tagged Python project needs a valid uv.lock; update and tag its editable branch", 422
        )
    adapted = bool(previous) and not resolved_here(tomllib.loads(previous), wheel)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        directory = Path(temporary)
        write_project(directory, manifest, wheel)
        if previous:
            (directory / "uv.lock").write_bytes(previous.encode("utf-8"))
        if progress:
            progress.step("resolving")
        # Upgrading duckdb only reads the runtime wheel again: the manifest pins its version and path.
        options = ["--locked"] if read_only and not adapted else ["--upgrade-package", "duckdb"]
        command(
            ["lock", "--python", sys.executable, *options],
            directory,
            allow_builds=allow_builds,
            progress=progress,
        )
        locked = (directory / "uv.lock").read_bytes().decode("utf-8")
        check_lock_sources(locked)
        return locked, adapted


def prepare(files, home, project, *, allow_builds=False, worktree=None):
    progress = Preparation(home, worktree, "installing", start=False)
    try:
        result = prepare_environment(files, home, project, allow_builds=allow_builds, progress=progress)
        # A cached environment starts no preparation; it only replaces a settled state other than ready.
        if (
            not progress.active
            and worktree
            and environment_status(home, worktree)["state"] in ("unprepared", "locked", "error")
        ):
            progress.step("cached")
        progress.finish("ready")
        try:
            prune_environments(InstancePaths(home).python_cache)
        except Exception:  # Housekeeping must not fail a prepared run.
            logger.warning("Python environment cleanup failed", exc_info=True)
        return result
    except Exception as error:
        if canceled():
            progress.cancel()
        else:
            progress.finish("error", error)
        raise


UNUSED = 7 * 86400


def prune_environments(root):
    """Keep active workers and recently used environments; cleanup never fails a run."""
    from filelock import Timeout

    def stale(path, age=UNUSED):
        try:
            return time.time() - path.stat().st_mtime >= age
        except FileNotFoundError:
            return False

    for directory in root.iterdir():
        if not directory.is_dir() or directory.name in ("wheels", "locks", "status"):
            continue
        marker = directory / "ready.json"
        # An unfinished preparation older than a day was interrupted; a running one holds the lock.
        if not (stale(marker) if marker.exists() else len(directory.name) == 64 and stale(directory, 86400)):
            continue
        try:
            with FileLock(str(directory) + ".lock", timeout=0):
                active = False
                for path in root.glob(directory.name + ".lease.*"):
                    try:
                        with FileLock(str(path), timeout=0):
                            pass
                        path.unlink(missing_ok=True)
                    except Timeout:
                        active = True
                if not active and (not marker.exists() or stale(marker)):
                    shutil.rmtree(directory)
        except (Timeout, FileNotFoundError):
            continue
        except OSError as error:
            logger.warning("Could not remove unused Python environment %s: %s", directory.name, error)
    for lock in root.glob("*.lock"):
        if len(lock.stem) == 64 and not (root / lock.stem).exists() and stale(lock, 86400):
            lock.unlink(missing_ok=True)
    current = runtime_signature()[:16]
    for wheels in (root / "wheels").glob("*"):
        if wheels.is_dir() and wheels.name != current and stale(wheels):
            try:
                with FileLock(str(root / "runtime.lock"), timeout=0):
                    shutil.rmtree(wheels)
            except Timeout:
                continue
            except OSError as error:
                logger.warning("Could not remove an old Python runtime wheel: %s", error)


def prepare_environment(files, home, project, *, allow_builds=False, progress=None):
    """Install the lock `lock_files` returned for this runtime."""
    manifest = validate_manifest(files["pyproject.toml"])
    if not files.get("uv.lock"):
        raise Problem("Save the Python project to generate uv.lock before execution", 422)
    check_lock_sources(files["uv.lock"])
    root = InstancePaths(home).python_cache
    root.mkdir(parents=True, exist_ok=True)
    signature = digest([project, files["pyproject.toml"], files["uv.lock"], runtime_signature()])
    directory = root / signature
    if progress and not (directory / "ready.json").exists():
        progress.start()
    with preparation_lock(root / (signature + ".lock")):
        if not (directory / "ready.json").exists():
            if progress:
                progress.step("runtime")
            shutil.rmtree(directory, ignore_errors=True)
            directory.mkdir()
            try:
                with preparation_lock(root / "runtime.lock"):
                    wheel = runtime_wheel(root / "wheels")
                write_project(directory, manifest, wheel)
                (directory / "uv.lock").write_bytes(files["uv.lock"].encode("utf-8"))
                if progress:
                    progress.step("installing")
                command(
                    ["sync", "--locked", "--no-install-project", "--python", sys.executable],
                    directory,
                    allow_builds=allow_builds,
                    progress=progress,
                )
                if progress:
                    progress.step("sdk")
                package = directory / "sdk" / "duckpad"
                (package / "_runtime").mkdir(parents=True)
                for name in MODULES:
                    shutil.copyfile(Path(__file__).with_name(name), package / "_runtime" / name)
                (package / "_runtime" / "__init__.py").write_text(
                    '"""Duckpad\'s execution worker, not part of the SDK."""\n'
                )
                (package / "__init__.py").write_text(sdk_package())
                shutil.copyfile(Path(__file__).with_name("py.typed"), package / "py.typed")
                site = (
                    directory
                    / ".venv"
                    / (
                        "Lib/site-packages"
                        if os.name == "nt"
                        else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
                    )
                )
                shutil.copytree(package, site / "duckpad")
                check_canceled()
                atomic_write(directory / "ready.json", json.dumps({"signature": signature}))
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
        elif progress and progress.active:
            progress.step("cached")
        (directory / "ready.json").touch()
    interpreter = directory / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        directory
        / ".venv"
        / (
            "Lib/site-packages"
            if os.name == "nt"
            else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
        )
    )
    return {
        "lease": str(directory) + ".lease",
        "interpreter": str(interpreter),
        "site_packages": str(site),
        "worker": str(directory / "sdk/duckpad/_runtime/worker_bootstrap.py"),
    }
