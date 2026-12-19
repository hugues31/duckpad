"""Project manifests, locked dependency resolution and the environment lifecycle."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from helpers import wait_run
from test_python_nodes import flow

from duckpad import python_environment
from duckpad.bundle import bundle_to_files, default_pyproject
from duckpad.paths import InstancePaths
from duckpad.python_environment import (
    effective_manifest,
    lock_files,
    migrate_manifest,
    runtime_tag,
    toml_value,
    validate_manifest,
)
from duckpad.util import Problem


@pytest.mark.parametrize(
    "setting",
    [
        'cache-dir = "/unapproved"',
        'find-links = ["file:///unapproved"]',
        'index = [{url = "https://unapproved.invalid/simple"}]',
        'override-dependencies = ["duckdb==0.1"]',
    ],
)
def test_manifest_cannot_configure_the_operator_resolver(setting):
    source = default_pyproject("Review").replace("package = false", "package = false\n" + setting)
    with pytest.raises(Problem, match=r"Only tool\.uv"):
        validate_manifest(source)


@pytest.mark.parametrize("table", ["project.optional-dependencies", "dependency-groups"])
@pytest.mark.parametrize(
    "dependency", ["duckpad", "duckpad[server]>=1", "helper @ file:///private", "duckdb>=1"]
)
def test_all_dependency_lists_enforce_the_runtime_policy(table, dependency):
    with pytest.raises(Problem):
        validate_manifest(default_pyproject("Review") + f'\n[{table}]\nextra = ["{dependency}"]\n')


def test_environment_resolution_preserves_windows_bytes(tmp_path, monkeypatch):
    from duckpad import python_environment as environment

    source = default_pyproject("Review").replace("\n", "\r\n")
    lock = "version = 1\r\nrevision = 3\r\n"
    wheel = tmp_path / "runtime.whl"
    wheel.write_bytes(b"runtime")
    monkeypatch.setattr(environment, "runtime_wheel", lambda _: wheel)

    def command(arguments, directory, **options):
        # uv resolves the server's effective manifest; the lock keeps its bytes.
        effective = effective_manifest(tomllib.loads(source))
        assert (directory / "pyproject.toml").read_bytes() == effective.encode()
        assert (directory / "uv.lock").read_bytes() == lock.encode()

    monkeypatch.setattr(environment, "command", command)
    # A lock without the server's DuckDB was resolved elsewhere: it is adapted to this runtime.
    assert environment.resolve_lock({"pyproject.toml": source, "uv.lock": lock}, tmp_path) == (lock, True)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_project_manifest_writes_preserve_existing_newlines(tmp_path, newline):
    from duckpad.util import atomic_write

    path = tmp_path / "pyproject.toml"
    source = default_pyproject("Review").replace("\n", newline)
    for _ in range(3):
        atomic_write(path, source)
        assert path.read_bytes() == source.encode("utf-8")
        source = path.read_bytes().decode("utf-8")
        validate_manifest(source)


def test_resolver_uses_only_operator_configuration_and_wheels(tmp_path, monkeypatch):
    from duckpad import python_environment as environment

    observed = []

    popen = subprocess.Popen

    def run(arguments, **options):
        observed.append((arguments, options))
        return popen([sys.executable, "-c", "pass"], **options)

    monkeypatch.setattr(environment.subprocess, "Popen", run)
    monkeypatch.setenv("UV_CONFIG_FILE", "/unapproved/config.toml")
    monkeypatch.setenv("UV_NO_CONFIG", "true")
    monkeypatch.setenv("UV_NO_BUILD", "false")
    for name in ("XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "APPDATA", "SYSTEMDRIVE", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    environment.command(["sync", "--locked"], tmp_path)
    arguments, options = observed[0]
    assert "--no-config" not in arguments and "--no-build" in arguments
    assert "UV_CONFIG_FILE" not in options["env"] and "UV_NO_BUILD" not in options["env"]
    assert "UV_NO_CONFIG" not in options["env"]
    for name in ("XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "APPDATA", "SYSTEMDRIVE", "USERPROFILE"):
        assert options["env"][name] == str(tmp_path)
    assert options["env"]["UV_PYTHON_DOWNLOADS"] == "never"
    assert options["env"]["UV_LINK_MODE"] == "copy"


def test_sql_only_launch_never_resolves_python_dependencies(services, monkeypatch):
    from duckpad import python_environment as environment

    store, _, _, engine = services
    tree = flow(services)

    def forbidden(*args, **kwargs):
        pytest.fail("SQL-only execution must not prepare Python")

    monkeypatch.setattr(environment, "lock_files", forbidden)
    monkeypatch.setattr(environment, "prepare", forbidden)
    assert wait_run(store, engine.launch(tree["id"], "dev", "source"))["status"] == "success"


def test_same_environment_supports_two_live_workers(services):
    store, _, _, engine = services
    tree = flow(services)
    for environment in ("dev", "prod"):
        run = wait_run(store, engine.launch(tree["id"], environment), timeout=30)
        assert run["status"] == "success", run["nodes"]
    assert (
        engine.context(tree["id"], "dev").db.process.pid != engine.context(tree["id"], "prod").db.process.pid
    )


def test_environment_cleanup_preserves_active_leases(tmp_path):
    from filelock import FileLock

    from duckpad.python_environment import prune_environments

    directory = tmp_path / "environment"
    directory.mkdir()
    marker = directory / "ready.json"
    marker.write_text("{}")
    os.utime(marker, (0, 0))
    with FileLock(str(directory) + ".lease.worker"):
        prune_environments(tmp_path)
        assert directory.exists()
    prune_environments(tmp_path)
    assert not directory.exists()


def test_environment_cleanup_errors_and_leftovers(tmp_path, monkeypatch):
    import shutil

    from duckpad import python_environment

    old = time.time() - 8 * 86400
    unused = tmp_path / "unused"
    (unused / "ready.json").parent.mkdir()
    (unused / "ready.json").write_text("{}")
    os.utime(unused / "ready.json", (old, old))
    interrupted = tmp_path / ("a" * 64)
    interrupted.mkdir()
    os.utime(interrupted, (old, old))
    (tmp_path / ("b" * 64 + ".lock")).write_text("")
    os.utime(tmp_path / ("b" * 64 + ".lock"), (old, old))
    wheels = tmp_path / "wheels" / "0123456789abcdef"
    wheels.mkdir(parents=True)
    os.utime(wheels, (old, old))
    real = shutil.rmtree

    def refuse(path, *args, **kwargs):
        if Path(path) == unused:
            raise PermissionError("busy")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(python_environment.shutil, "rmtree", refuse)
    python_environment.prune_environments(tmp_path)
    assert unused.exists()
    assert not interrupted.exists() and not wheels.exists()
    assert not (tmp_path / ("b" * 64 + ".lock")).exists()


def test_unrelated_save_merges_a_concurrent_dependency_change(services):
    _, projects, _, _ = services
    tree = flow(services)
    base = projects.snapshot(tree["id"])
    files = base["files"]
    edited = files["pyproject.toml"].replace('version = "0.1.0"', 'version = "0.1.1"')
    assert edited != files["pyproject.toml"]
    changed = projects.write(tree["id"], base["revision"], {**files, "pyproject.toml": edited})
    saved = projects.write(tree["id"], base["revision"], {**files, "README.md": "Unrelated edit\n"})
    assert saved["files"]["README.md"] == "Unrelated edit\n"
    assert saved["files"]["pyproject.toml"] == edited
    assert saved["files"]["uv.lock"] == changed["files"]["uv.lock"]
    both = files["pyproject.toml"].replace('version = "0.1.0"', 'version = "0.2.0"')
    # Editing the manifest on both sides still needs a reviewed resolution.
    with pytest.raises(Problem) as refused:
        projects.write(tree["id"], base["revision"], {**files, "pyproject.toml": both})
    assert refused.value.status == 409


def test_dependency_resolution_does_not_hold_repository_lock(services, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from duckpad import python_environment

    _, projects, _, _ = services
    tree = flow(services)
    snapshot = projects.snapshot(tree["id"])
    resolve = python_environment.lock_files

    def resolve_while_readable(*args, **kwargs):
        with ThreadPoolExecutor(1) as executor:
            assert executor.submit(projects.snapshot, tree["id"]).result(timeout=2)["revision"]
        return resolve(*args, **kwargs)

    monkeypatch.setattr(python_environment, "lock_files", resolve_while_readable)
    projects.write(
        tree["id"], snapshot["revision"], {**snapshot["files"], "README.md": "Updated description\n"}
    )


LOCK = """version = 1
revision = 3

[[package]]
name = "pytz"
version = "2024.1"
source = {{ registry = '{registry}' }}
wheels = [{{ {file}, hash = "sha256:00" }}]
"""


def lock(registry="https://pypi.org/simple", file="url = 'https://files.pythonhosted.org/packages/pytz.whl'"):
    return LOCK.format(registry=registry, file=file)


@pytest.mark.parametrize(
    "foreign",
    [
        lock("http://127.0.0.1:9/simple", "url = 'http://127.0.0.1:9/pytz.whl'"),
        lock(file="url = 'http://127.0.0.1:9/pytz.whl'"),
        lock(file="path = '/srv/elsewhere/pytz.whl'"),
    ],
)
def test_locks_only_take_packages_from_operator_sources(tmp_path, monkeypatch, foreign):
    from duckpad import python_environment as environment

    manifest = default_pyproject("Review")
    wheel = tmp_path / "runtime.whl"
    wheel.write_bytes(b"runtime")
    monkeypatch.setattr(environment, "runtime_wheel", lambda _: wheel)
    monkeypatch.setattr(environment, "command", lambda *args, **kwargs: pytest.fail("uv must not run"))
    files = {"pyproject.toml": manifest, "uv.lock": foreign}
    with pytest.raises(Problem, match="source the server does not use"):
        environment.resolve_lock(files, tmp_path, read_only=True)
    with pytest.raises(Problem, match="source the server does not use"):
        environment.prepare_environment(files, tmp_path, "project")

    def command(arguments, directory, **options):
        # An editable branch resolves a foreign lock again from its manifest.
        assert not (directory / "uv.lock").exists()
        (directory / "uv.lock").write_bytes(lock().encode())

    monkeypatch.setattr(environment, "command", command)
    assert environment.resolve_lock(files, tmp_path) == (lock(), False)


def test_operator_indexes_replace_pypi_in_locks(tmp_path, monkeypatch):
    from duckpad.python_environment import check_lock_sources

    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://mirror.example/simple/")
    monkeypatch.setenv("UV_FIND_LINKS", f"{tmp_path},https://wheels.example/")
    with pytest.raises(Problem):
        check_lock_sources(lock())
    # Literal TOML strings keep Windows paths intact.
    check_lock_sources(lock("https://mirror.example/simple", "url = 'https://mirror.example/files/pytz.whl'"))
    check_lock_sources(lock(str(tmp_path), f"path = '{tmp_path / 'pytz.whl'}'"))
    check_lock_sources(lock("https://wheels.example", "url = 'https://wheels.example/pytz.whl'"))


@pytest.mark.parametrize(
    ("name", "path", "accepted"),
    [
        ("duckdb", ".duckpad-runtime/duckdb-2.0.0-cp311-cp311-macosx_11_0_arm64.whl", True),
        ("duckdb", ".duckpad-runtime/../duckdb-2.0.0-py3-none-any.whl", False),
        ("duckdb", "wheels/duckdb-2.0.0-py3-none-any.whl", False),
        ("pytz", ".duckpad-runtime/duckdb-2.0.0-py3-none-any.whl", False),
    ],
)
def test_locks_take_duckdb_from_a_runtime_wheel_only(name, path, accepted):
    from duckpad.python_environment import check_lock_sources

    # Any server's runtime wheel: preparation resolves the lock again for this one.
    text = f'version = 1\n\n[[package]]\nname = "{name}"\nversion = "2.0.0"\nsource = {{ path = "{path}" }}\n'
    if accepted:
        check_lock_sources(text)
    else:
        with pytest.raises(Problem, match="source the server does not use"):
            check_lock_sources(text)


def resolved_elsewhere(lock, change):
    """A lock another server resolved: another Python version, DuckDB release and wheel, or the same
    wheel built for another CPU."""
    major, minor = sys.version_info[:2]
    if change in ("python", "all"):
        lock = lock.replace(
            f'requires-python = "=={major}.{minor}.*"', f'requires-python = "=={major}.{minor - 1}.*"'
        )
    if change in ("duckdb", "all"):
        other = f"duckdb-2.0.0-cp{major}{minor - 1}-cp{major}{minor - 1}-macosx_11_0_arm64.whl"
        lock = lock.replace(runtime_tag(), other).replace(
            f'name = "duckdb"\nversion = "{duckdb.__version__}"', 'name = "duckdb"\nversion = "2.0.0"'
        )
    if change in ("cpu", "all"):
        lock = re.sub(r'(filename = "duckdb-[^"]+", hash = "sha256:)[0-9a-f]{64}', r"\g<1>" + "0" * 64, lock)
    return lock


@pytest.mark.parametrize("change", ["python", "duckdb", "cpu"])
def test_tags_adapt_a_lock_resolved_for_another_runtime(services, change):
    store, projects, _, _ = services
    files = projects.snapshot(flow(services)["id"])["files"]
    foreign = resolved_elsewhere(files["uv.lock"], change)
    assert foreign != files["uv.lock"]
    # The tag gets the lock this server resolves for its manifest, without an edit.
    assert lock_files({**files, "uv.lock": foreign}, store.home, read_only=True) == (files["uv.lock"], True)


def test_project_moved_from_another_server_runs_on_its_branch_and_tags_without_edits(services):
    from duckpad.jobs import Jobs
    from duckpad.schemas import JobLaunch, NewJob

    store, projects, catalog, engine = services
    tree = flow(services)
    snapshot = projects.snapshot(tree["id"])
    files = snapshot["files"]
    # The other server locked the project when tzdata 2025.2 was the newest release.
    pinned = files["pyproject.toml"].replace("tzdata>=2025.2", "tzdata==2025.2")
    older, _ = lock_files({**files, "pyproject.toml": pinned}, store.home)
    committed = resolved_elsewhere(older.replace('specifier = "==2025.2"', 'specifier = ">=2025.2"'), "all")
    snapshot = projects.write(tree["id"], snapshot["revision"], {**files, "uv.lock": committed}, relock=False)
    assert snapshot["files"]["uv.lock"] == committed

    run = wait_run(store, engine.launch(tree["id"], "dev"), timeout=180)
    assert run["status"] == "success", run
    # The run adapted the lock in scratch space, keeping its tzdata: the branch is unchanged.
    after = projects.snapshot(tree["id"])
    assert after["commit"] == snapshot["commit"] and after["files"]["uv.lock"] == committed
    adapted, changed = lock_files(after["files"], store.home)
    assert changed and runtime_tag() in adapted
    assert 'name = "tzdata"\nversion = "2025.2"' in adapted

    # A tag of that commit prepares on its own and runs read-only.
    shutil.rmtree(InstancePaths(store.home).python_cache / "locks")
    projects.versioning.create_tag(tree["id"], "moved", snapshot["commit"], "Moved from another server")
    jobs = Jobs(SimpleNamespace(store=store, projects=projects, catalog=catalog, engine=engine))
    jobs.create(
        tree["project"],
        NewJob(slug="moved", name="Moved", environment="dev", target={"kind": "tag", "ref": "moved"}),
        {"id": "reviewer", "username": "reviewer"},
    )
    for _ in range(2):  # Resolved, then cached.
        run = wait_run(
            store, jobs.launch("moved", JobLaunch(), {"id": "operator", "username": "operator"}), 180
        )
        assert run["status"] == "success", run
        assert run["commit"] == snapshot["commit"]
        assert projects.snapshot(run["worktree"])["files"]["uv.lock"] == committed


def test_a_python_project_of_an_earlier_release_from_another_server_runs_without_edits(services):
    """Files as Duckpad 0.30.0 wrote them on another server: unversioned, with that server's
    Python, DuckDB pin and wheel in the manifest and its lock. They open, run on their branch and
    from a tag, and the next save writes the current format with this server's lock."""
    from duckpad import project_format
    from duckpad.jobs import Jobs
    from duckpad.python_contract import parse_python
    from duckpad.schemas import JobLaunch, NewJob
    from duckpad.util import dumps

    store, projects, catalog, engine = services
    tree = flow(services)
    files = projects.snapshot(tree["id"])["files"]
    major, minor = sys.version_info[:2]
    elsewhere = f"duckdb-2.0.0-cp{major}{minor - 1}-cp{major}{minor - 1}-macosx_11_0_arm64.whl"
    manifest = (
        files["pyproject.toml"]
        .replace(
            'readme = "README.md"\n', f'readme = "README.md"\nrequires-python = "=={major}.{minor - 1}.*"\n'
        )
        .replace('dependencies = ["tzdata', 'dependencies = ["duckdb==2.0.0", "tzdata')
    )
    manifest += f'\n[tool.uv.sources]\nduckdb = {{ path = ".duckpad-runtime/{elsewhere}" }}\n'
    graph = json.loads(files["flow.json"])
    del graph["format"]
    for edge in graph["edges"]:
        edge["sourceHandle"], edge["targetHandle"] = edge.pop("source_handle"), edge.pop("target_handle")
    code = files["nodes/python.py"]
    graph["nodes"][1]["python_contract"] = {**parse_python(code), "label": "Split"}
    earlier = {
        **files,
        "flow.json": dumps(graph),
        "pyproject.toml": manifest,
        "uv.lock": resolved_elsewhere(files["uv.lock"], "all"),
    }
    path = Path(tree["path"])
    for name, text in earlier.items():
        (path / name).write_text(text, newline="")  # The bytes Duckpad wrote, on Windows too.
    projects.git(path, "commit", "-qam", "Saved by Duckpad 0.30.0 on another server")
    snapshot = projects.snapshot(tree["id"])
    assert snapshot["files"] == earlier
    assert snapshot["bundle"] is not None and snapshot["diagnostics"] == [], snapshot["diagnostics"]

    run = wait_run(store, engine.launch(tree["id"], "dev"), timeout=180)
    assert run["status"] == "success", run
    assert projects.snapshot(tree["id"])["commit"] == snapshot["commit"]

    projects.versioning.create_tag(tree["id"], "earlier", snapshot["commit"], "Saved by Duckpad 0.30.0")
    jobs = Jobs(SimpleNamespace(store=store, projects=projects, catalog=catalog, engine=engine))
    jobs.create(
        tree["project"],
        NewJob(slug="earlier", name="Earlier", environment="dev", target={"kind": "tag", "ref": "earlier"}),
        {"id": "reviewer", "username": "reviewer"},
    )
    run = wait_run(
        store, jobs.launch("earlier", JobLaunch(), {"id": "operator", "username": "operator"}), 180
    )
    assert run["status"] == "success", run
    assert projects.snapshot(run["worktree"])["files"] == earlier

    bundle = snapshot["bundle"]
    bundle["flow"]["name"] = "Moved"
    saved = projects.write(tree["id"], snapshot["revision"], bundle_to_files(bundle))["files"]
    assert json.loads(saved["flow.json"])["format"] == project_format.FORMAT
    assert saved["pyproject.toml"] == files["pyproject.toml"]
    assert saved["uv.lock"] == files["uv.lock"]


def test_migrated_manifest_keeps_the_lock_earlier_releases_resolved(services, tmp_path):
    store, _, _, _ = services
    major, minor = sys.version_info[:2]
    released = (
        '[project]\nname = "duckpad-project-review"\nversion = "0.1.0"\nreadme = "README.md"\n'
        f'requires-python = "=={major}.{minor}.*"\n'
        f'dependencies = ["duckdb=={duckdb.__version__}", "tzdata>=2025.2"]\n'
        "\n[tool.uv]\npackage = false\n\n[tool.duckpad]\nsdk-contract = 1\n"
        f'\n[tool.uv.sources]\nduckdb = {{ path = ".duckpad-runtime/{runtime_tag()}" }}\n'
    )
    # Resolve as Duckpad 0.30.0 did: the committed manifest beside the runtime wheel.
    wheel = python_environment.runtime_wheel(InstancePaths(store.home).python_cache / "wheels")
    (tmp_path / ".duckpad-runtime").mkdir()
    shutil.copyfile(wheel, tmp_path / ".duckpad-runtime" / wheel.name)
    (tmp_path / "pyproject.toml").write_text(released)
    (tmp_path / "README.md").write_text("")
    python_environment.command(["lock", "--python", sys.executable], tmp_path)
    lock = (tmp_path / "uv.lock").read_text()
    migrated = migrate_manifest(released)
    assert migrated == default_pyproject("Review")
    # The effective manifest resolves to the same lock: the tags of earlier releases keep theirs.
    assert lock_files({"pyproject.toml": migrated, "uv.lock": lock}, store.home, read_only=True) == (
        lock,
        False,
    )


@pytest.mark.parametrize("table", ["optional-dependencies", "dependency-groups"])
def test_dependency_tables_must_be_tables(table):
    manifest = default_pyproject("Review")
    manifest = (
        manifest.replace("[tool.uv]", f'{table} = ["requests"]\n\n[tool.uv]', 1)
        if table == "optional-dependencies"
        else f'{table} = ["requests"]\n' + manifest
    )
    with pytest.raises(Problem, match="tables of lists"):
        validate_manifest(manifest)


@pytest.mark.parametrize(
    ("addition", "message"),
    [
        ('requires-python = ">=3.11"\n', "supplies the Python version"),
        ('"duckdb==2.0.1", ', "supplies DuckDB"),
        ('\n[tool.uv.sources]\nduckdb = { path = ".duckpad-runtime/duckdb.whl" }\n', "supplies DuckDB"),
        ('\n[tool.uv.sources]\nhelpers = { index = "internal" }\n', r"remove \[tool\.uv\.sources\]"),
    ],
)
def test_manifest_leaves_the_runtime_to_the_server(addition, message):
    manifest = default_pyproject("Review")
    if addition.startswith("requires-python"):
        manifest = manifest.replace('readme = "README.md"\n', 'readme = "README.md"\n' + addition)
    elif addition.startswith('"duckdb'):
        manifest = manifest.replace('["tzdata', "[" + addition + '"tzdata')
    else:
        manifest += addition
    with pytest.raises(Problem, match=message):
        validate_manifest(manifest)


@pytest.mark.parametrize(
    ("contract", "message"),
    [
        (1, "uses SDK contract 1, which this server no longer runs: it supports SDK contracts 2 to 3"),
        (2, None),
        (3, None),
        (
            4,
            "This project needs a newer Duckpad: it uses SDK contract 4, this server supports SDK contracts 2 to 3",
        ),
        ('"3"', r"Set tool\.duckpad\.sdk-contract"),
        ("true", r"Set tool\.duckpad\.sdk-contract"),
    ],
)
def test_server_runs_every_supported_sdk_contract(monkeypatch, contract, message):
    monkeypatch.setattr(python_environment, "MIN_SDK_CONTRACT", 2)
    monkeypatch.setattr(python_environment, "SDK_CONTRACT", 3)
    manifest = default_pyproject("Review").replace("sdk-contract = 1", f"sdk-contract = {contract}")
    if message is None:
        validate_manifest(manifest)
    else:
        with pytest.raises(Problem, match=message) as refused:
            validate_manifest(manifest)
        assert refused.value.status == 422
    with pytest.raises(Problem, match=r"Set tool\.duckpad\.sdk-contract"):
        validate_manifest(default_pyproject("Review").replace("sdk-contract = 1\n", ""))


def test_effective_manifest_adds_the_server_runtime():
    manifest = validate_manifest(
        default_pyproject("Review").replace(
            'readme = "README.md"\n', 'readme = "README.md"\ndescription = "Ignored"\n'
        )
        + '\n[project.optional-dependencies]\n"report \\"pdf\\"" = ["humanize"]\n'
        + '\n[dependency-groups]\nchecks = ["humanize", {include-group = "base"}]\nbase = []\n'
    )
    effective = tomllib.loads(effective_manifest(manifest))
    major, minor = sys.version_info[:2]
    assert effective == {
        "project": {
            "name": "duckpad-project-review",
            "version": "0.1.0",
            "optional-dependencies": {'report "pdf"': ["humanize"]},
            "requires-python": f"=={major}.{minor}.*",
            "dependencies": ["tzdata>=2025.2", f"duckdb=={duckdb.__version__}"],
        },
        "dependency-groups": {"checks": ["humanize", {"include-group": "base"}], "base": []},
        "tool": {
            "uv": {"package": False, "sources": {"duckdb": {"path": f".duckpad-runtime/{runtime_tag()}"}}}
        },
    }


@pytest.mark.parametrize(
    "value", ['quote " and \\ backslash', "tab\tline\nbreak\x01\x7f", "café 東京 😀", 3, True]
)
def test_effective_manifest_values_read_back_unchanged(value):
    assert tomllib.loads(f"value = {toml_value(value)}")["value"] == value


# The manifest Duckpad 0.28.0 to 0.30.0 generated, then the one 0.17.0 to 0.27.0 generated on Windows.
RELEASED = """[project]
name = "duckpad-project-revenue"
version = "0.1.0"
readme = "README.md"
requires-python = "==3.12.*"
dependencies = ["duckdb==2.0.1", "tzdata>=2025.2"]

[tool.uv]
package = false

[tool.duckpad]
sdk-contract = 1

[tool.uv.sources]
duckdb = { path = ".duckpad-runtime/duckdb-2.0.1-cp312-abi3-linux_x86_64.whl" }
"""
EARLIER = RELEASED.replace('"duckdb==2.0.1", "tzdata>=2025.2"', '"duckdb==1.3.2", "pytz>=2024.1"').replace(
    "duckdb-2.0.1-cp312-abi3-linux_x86_64.whl", "duckdb-1.3.2-cp312-cp312-win_amd64.whl"
)


def test_manifest_migration_removes_the_runtime_of_earlier_releases():
    assert migrate_manifest(RELEASED) == default_pyproject("Revenue")
    assert migrate_manifest(EARLIER) == default_pyproject("Revenue").replace("tzdata>=2025.2", "pytz>=2024.1")
    crlf = RELEASED.replace("\n", "\r\n")
    assert migrate_manifest(crlf) == default_pyproject("Revenue").replace("\n", "\r\n")
    for text in (RELEASED, EARLIER, crlf):
        validate_manifest(migrate_manifest(text))
        assert migrate_manifest(migrate_manifest(text)) == migrate_manifest(text)


@pytest.mark.parametrize(
    ("edited", "migrated"),
    [
        (
            # One requirement per line, with comments, and a comment above the next table.
            '[project]\nname = "x"\nrequires-python = "==3.12.*"  # Server\ndependencies = [\n'
            '    "duckdb==2.0.1",  # Runtime\n    "tzdata>=2025.2",\n    "humanize",\n]\n\n'
            '[tool.uv]\npackage = false\n\n[tool.uv.sources]\n# DuckDB\nduckdb = { path = "x.whl" }\n\n'
            "# Duckpad\n[tool.duckpad]\nsdk-contract = 1\n",
            '[project]\nname = "x"\ndependencies = [\n    "tzdata>=2025.2",\n    "humanize",\n]\n\n'
            "[tool.uv]\npackage = false\n\n# Duckpad\n[tool.duckpad]\nsdk-contract = 1\n",
        ),
        (
            # Last requirement, literal strings and the source inline in [tool.uv].
            "[project]\nname = 'x'\ndependencies = ['tzdata', 'DuckDB == 1.4.0']\nrequires-python = '>=3.11'\n"
            "[tool.uv]\npackage = false\nsources = { duckdb = { path = 'x.whl' } }\n"
            "[tool.duckpad]\nsdk-contract = 1\n",
            "[project]\nname = 'x'\ndependencies = ['tzdata']\n[tool.uv]\npackage = false\n"
            "[tool.duckpad]\nsdk-contract = 1\n",
        ),
        (
            # The last requirement on a line of its own takes the comma before it; a source table.
            '[project]\nname = "x"\ndependencies = ["a",\n  "duckdb==2.0.1"]\n\n[tool.uv]\npackage = false\n\n'
            '[tool.uv.sources.duckdb]\npath = "x.whl"\n\n[tool.duckpad]\nsdk-contract = 1\n',
            '[project]\nname = "x"\ndependencies = ["a"]\n\n[tool.uv]\npackage = false\n\n'
            "[tool.duckpad]\nsdk-contract = 1\n",
        ),
        (
            # The only requirement, and another source that validation then reports.
            '[project]\nname = "x"\ndependencies = ["duckdb==2.0.1"]\n\n[tool.uv]\npackage = false\n\n'
            '[tool.uv.sources]\nduckdb = { path = "x.whl" }\nhelpers = { index = "internal" }\n\n'
            "[tool.duckpad]\nsdk-contract = 1\n",
            '[project]\nname = "x"\ndependencies = []\n\n[tool.uv]\npackage = false\n\n'
            '[tool.uv.sources]\nhelpers = { index = "internal" }\n\n[tool.duckpad]\nsdk-contract = 1\n',
        ),
    ],
)
def test_manifest_migration_keeps_hand_edits(edited, migrated):
    assert migrate_manifest(edited) == migrated
    assert migrate_manifest(migrated) == migrated


@pytest.mark.parametrize(
    "text",
    [
        default_pyproject("Review"),
        "[project\nname = 'invalid TOML'\n",
        # Shapes the migration does not recognize stay for validation to report.
        '[project]\nname = "x"\nrequires-python = """==3.12.*"""\ndependencies = ["duckdb>=2"]\n',
        '[project]\nname = "x"\n\n[tool.other]\nrequires-python = "==3.12.*"\ndependencies = ["duckdb==2.0.1"]\n',
        'project.requires-python = "==3.12.*"\n\n[tool.uv.sources]\nduckdb = { path = "x.whl", editable = {} }\n',
    ],
)
def test_manifest_migration_leaves_other_shapes_unchanged(text):
    assert migrate_manifest(text) == text


@pytest.mark.parametrize(("configured", "seconds"), [(None, 900), ("", 900), (" 60 ", 60)])
def test_dependency_setup_timeout_is_configurable(monkeypatch, configured, seconds):
    monkeypatch.delenv(python_environment.SETUP_TIMEOUT, raising=False)
    if configured is not None:
        monkeypatch.setenv(python_environment.SETUP_TIMEOUT, configured)
    assert python_environment.setup_timeout() == seconds


@pytest.mark.parametrize("configured", ["0", "-1", "1.5", "10m", "inf"])
def test_an_invalid_dependency_setup_timeout_stops_the_start(tmp_path, monkeypatch, configured):
    from duckpad.app import create_app

    monkeypatch.setenv("DUCKPAD_PYTHON_SETUP_TIMEOUT_SECONDS", configured)
    with pytest.raises(Problem, match="DUCKPAD_PYTHON_SETUP_TIMEOUT_SECONDS must be a positive whole number"):
        create_app(tmp_path / "instance", watch=False)
    assert not (tmp_path / "instance").exists()
