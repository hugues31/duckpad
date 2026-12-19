import copy
import json
import sys
import tomllib
from pathlib import Path

import duckdb
import pytest
from helpers import example_bundle, wait_until

from duckpad.bundle import bundle_to_files, files_to_bundle
from duckpad.util import Problem


def test_new_project_has_a_dependency_manifest_and_separate_markdown(services, tmp_path):
    _, projects, _, _ = services
    bundle = example_bundle(tmp_path / "input.csv")
    text = "# Revenue\n\nBusiness context: 東京.\n\n- Preserve **Markdown**."
    bundle["documentation"] = {"project": text, "nodes": {"filter": "Qualifying orders"}}
    worktree = projects.create('Revenue / "2026"', bundle)
    snapshot = projects.snapshot(worktree["id"], committed=True)
    files = snapshot["files"]
    assert files["README.md"] == text
    assert json.loads(files["documentation.json"]) == {"nodes": {"filter": "Qualifying orders"}}
    manifest = tomllib.loads(files["pyproject.toml"])
    assert manifest["project"] == {
        "name": "duckpad-project-revenue-2026",
        "version": "0.1.0",
        "readme": "README.md",
        "requires-python": f"=={sys.version_info.major}.{sys.version_info.minor}.*",
        "dependencies": [f"duckdb=={duckdb.__version__}", "tzdata>=2025.2"],
    }
    assert manifest["tool"]["uv"]["package"] is False
    assert snapshot["bundle"]["documentation"] == bundle["documentation"]
    assert not snapshot["diagnostics"]
    assert bundle_to_files(snapshot["bundle"]) == files
    assert projects.git(worktree["path"], "check-ignore", ".venv/lib/package.py")


@pytest.mark.parametrize(
    ("marker", "readme"), [("", "Current context"), (', "format": 1', None), (', "format": 1', "")]
)
def test_project_documentation_in_json_is_rejected(marker, readme):
    files = {
        "flow.json": '{"name":"Existing", "nodes":[], "edges":[]' + marker + "}",
        "documentation.json": '{"project":"Original context", "nodes":{"one":"Node context"}}',
    }
    if readme is not None:
        files["README.md"] = readme
    original = dict(files)
    with pytest.raises(Problem, match=r"Move project documentation.*README\.md"):
        files_to_bundle(files)
    assert files == original


@pytest.mark.parametrize("readme", [None, ""])
def test_project_documentation_of_unversioned_projects_moves_to_an_empty_readme(readme):
    files = {
        "flow.json": '{"name":"Existing", "nodes":[], "edges":[]}',
        "documentation.json": '{"project":"Original context", "nodes":{"one":"Node context"}}',
    }
    if readme is not None:
        files["README.md"] = readme
    bundle = files_to_bundle(files)
    assert bundle["documentation"] == {"project": "Original context", "nodes": {"one": "Node context"}}
    saved = bundle_to_files(bundle)
    assert saved["README.md"] == "Original context"
    assert json.loads(saved["documentation.json"]) == {"nodes": {"one": "Node context"}}


@pytest.mark.parametrize("readme", [None, "", "# Current context"])
def test_project_documentation_comes_only_from_readme(readme):
    files = {"flow.json": "{}", "documentation.json": '{"nodes":{"one":"Node context"}}'}
    if readme is not None:
        files["README.md"] = readme
    documentation = files_to_bundle(files)["documentation"]
    assert documentation == {"nodes": {"one": "Node context"}, **({"project": readme} if readme else {})}


def test_raw_manifest_survives_bundle_saves_and_documentation_reconciliation(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Dependencies", example_bundle(tmp_path / "input.csv"))
    snapshot = projects.snapshot(worktree["id"])
    manifest = (
        snapshot["files"]["pyproject.toml"].replace(
            f'"duckdb=={duckdb.__version__}"', f'"duckdb=={duckdb.__version__}", "pandas>=2"'
        )
        + '\n# Preserve custom configuration.\n[tool.custom]\nvalue = "custom"\n'
    )
    files = {**snapshot["files"], "pyproject.toml": manifest, "README.md": "# Context\n"}
    saved = projects.write(worktree["id"], snapshot["revision"], files)
    bundle = saved["bundle"]
    bundle["documentation"]["nodes"] = {"filter": "Filter context"}
    bundle["flow"]["nodes"] = [n for n in bundle["flow"]["nodes"] if n["id"] != "filter"]
    bundle["flow"]["edges"] = []
    result = projects.write(worktree["id"], saved["revision"], bundle_to_files(bundle))
    committed = projects.snapshot(worktree["id"], committed=True)
    assert result["files"] == committed["files"]
    assert committed["files"]["pyproject.toml"] == manifest
    assert committed["files"]["README.md"] == "# Context\n"
    assert "project" not in json.loads(committed["files"]["documentation.json"])
    assert not committed["bundle"]["documentation"]["nodes"]


@pytest.mark.parametrize("name", ["README.md", "pyproject.toml"])
def test_new_files_are_watched_and_conflicting_ui_edits_are_recoverable(services, name):
    _, projects, _, _ = services
    worktree = projects.create("Concurrent edits")
    initial = projects.snapshot(worktree["id"])
    external = initial["files"][name] + "\n# External edit\n"
    projects.start_watcher()
    Path(worktree["path"], name).write_text(external, encoding="utf-8")
    wait_until(
        lambda: projects.snapshot(worktree["id"], committed=True)["files"][name] == external,
        message="External edit was not committed",
    )
    proposal = {**initial["files"], name: initial["files"][name] + "\n# UI edit\n"}
    with pytest.raises(Problem, match="Concurrent edits conflict"):
        projects.write(worktree["id"], initial["revision"], proposal)
    conflict = projects.snapshot(worktree["id"])["conflicts"][0]
    assert conflict["paths"] == [name]
    assert conflict["current"][name] == external
    resolved = projects.resolve(conflict["id"], "proposal")
    assert resolved["files"][name] == proposal[name]
    assert projects.revision_files(worktree["path"], initial["commit"])[name] == initial["files"][name]


def test_invalid_toml_is_saved_with_a_file_diagnostic_and_can_be_repaired(services):
    _, projects, _, _ = services
    worktree = projects.create("TOML validation")
    before = projects.snapshot(worktree["id"])
    files = {**before["files"], "pyproject.toml": "[project\n"}
    invalid = projects.write(worktree["id"], before["revision"], files)
    assert invalid["bundle"] is not None
    assert invalid["diagnostics"][0]["file"] == "pyproject.toml"
    assert projects.snapshot(worktree["id"], committed=True)["files"]["pyproject.toml"] == "[project\n"
    # Saving another panel must not replace the invalid draft with generated defaults.
    bundle = copy.deepcopy(invalid["bundle"])
    bundle["documentation"]["project"] = "Business context"
    assert bundle_to_files(bundle)["pyproject.toml"] == "[project\n"
    repaired = projects.write(worktree["id"], invalid["revision"], before["files"])
    assert not repaired["diagnostics"]


@pytest.mark.parametrize("name", ["README.md", "pyproject.toml"])
def test_new_project_files_cannot_read_symlink_targets(services, tmp_path, name):
    _, projects, _, _ = services
    worktree = projects.create("Links")
    target = tmp_path / "private.txt"
    target.write_text("Private content")
    path = Path(worktree["path"], name)
    path.unlink()
    path.symlink_to(target)
    with pytest.raises(Problem, match="symbolic links"):
        projects.snapshot(worktree["id"])


def test_project_files_cannot_be_reached_through_a_folder_linked_outside(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Linked folder")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.sql").write_text("SELECT 'private'")
    Path(worktree["path"], "nodes").symlink_to(outside, target_is_directory=True)
    with pytest.raises(Problem, match="symbolic links"):
        projects.read_files(worktree)


def test_worktree_files_are_read_by_declared_name_in_a_stable_order(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Reading", example_bundle(tmp_path / "input.csv"))
    path = Path(worktree["path"])
    before = projects.read_files(worktree)
    assert list(before) == [
        "flow.json",
        "documentation.json",
        "README.md",
        "pyproject.toml",
        "templates/filter.sql",
        "templates/source.sql",
        "templates/total.sql",
    ]
    for name, content in {
        "modules/pricing/rates.py": "RATE = 2\n",
        "modules/shared.py": "VALUE = 1\n",
        "components/tour/clean.sql": "SELECT 1;\n",
        "components/tour.json": "{}",
        "nodes/b.py": "# Python node\n",
        "nodes/a.sql": "SELECT 'é';\n",
        # Not project definitions: an undeclared name, an undeclared location, a folder named as a file.
        "nodes/not a node.sql": "SELECT 1;\n",
        "notes.txt": "Private notes",
        "templates/folder.sql/inside.sql": "SELECT 1;\n",
    }.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(content, encoding="utf-8")
    (path / "README.md").unlink()
    files = projects.read_files(worktree)
    assert list(files) == [
        "flow.json",
        "documentation.json",
        "pyproject.toml",
        "templates/filter.sql",
        "templates/source.sql",
        "templates/total.sql",
        "nodes/a.sql",
        "nodes/b.py",
        "components/tour.json",
        "components/tour/clean.sql",
        "modules/pricing/rates.py",
        "modules/shared.py",
    ]
    assert files["nodes/a.sql"] == "SELECT 'é';\n" and files["modules/pricing/rates.py"] == "RATE = 2\n"
    assert {name: files[name] for name in before if name != "README.md"} == {
        name: text for name, text in before.items() if name != "README.md"
    }
