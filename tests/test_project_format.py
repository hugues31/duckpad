"""The project file format: a marker in flow.json, migrations from older formats, newer ones refused."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from helpers import example_bundle

from duckpad import project_format
from duckpad.archive import archive_bundle, read_archive
from duckpad.bundle import bundle_to_files, files_to_bundle
from duckpad.components import group
from duckpad.git.workspace import require_valid
from duckpad.templates import parse_template
from duckpad.util import Problem, dumps


def unversioned(files):
    """The same files as an earlier release wrote them: no marker, React Flow's edge handles."""
    flow = json.loads(files["flow.json"])
    flow.pop("format")
    for edge in flow["edges"]:
        edge["sourceHandle"] = edge.pop("source_handle")
        edge["targetHandle"] = edge.pop("target_handle")
    return {**files, "flow.json": dumps(flow)}


def with_format(files, value):
    flow = json.loads(files["flow.json"])
    return {**files, "flow.json": dumps({**flow, "format": value})}


def write(path, files):
    for name, text in files.items():
        target = Path(path) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, newline="")


def test_saved_files_declare_the_format_and_bundles_do_not(tmp_path):
    files = bundle_to_files(example_bundle(tmp_path / "input.csv"))
    assert json.loads(files["flow.json"])["format"] == project_format.FORMAT
    assert "format" not in files_to_bundle(files)["flow"]


def test_an_unversioned_project_is_read_migrated_and_saved_in_the_current_format(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Earlier", example_bundle(tmp_path / "input.csv"))
    current = projects.snapshot(worktree["id"])["files"]
    old = unversioned(current)
    old["documentation.json"] = dumps({"project": "Written before README.md", "nodes": {}})
    old["README.md"] = ""
    write(worktree["path"], old)

    snapshot = projects.snapshot(worktree["id"])
    assert snapshot["bundle"] is not None, snapshot["diagnostics"]
    assert snapshot["files"]["flow.json"] == old["flow.json"]
    assert all("source_handle" in edge for edge in snapshot["bundle"]["flow"]["edges"])
    assert snapshot["bundle"]["documentation"]["project"] == "Written before README.md"
    assert not snapshot["warnings"]

    bundle = snapshot["bundle"]
    bundle["flow"]["name"] = "Earlier, migrated"
    saved = projects.write(worktree["id"], snapshot["revision"], bundle_to_files(bundle))
    files = projects.snapshot(worktree["id"], committed=True)["files"]
    flow = json.loads(files["flow.json"])
    assert flow["format"] == project_format.FORMAT
    assert flow["name"] == "Earlier, migrated"
    assert files["README.md"] == "Written before README.md"
    assert json.loads(files["documentation.json"]) == {"nodes": {}}
    assert all({"source_handle", "target_handle"} <= edge.keys() for edge in flow["edges"])
    assert not any({"sourceHandle", "targetHandle"} & edge.keys() for edge in flow["edges"])
    assert saved["bundle"]["flow"] == {**bundle["flow"]}


def test_migrations_keep_their_own_output():
    """Read-only worktrees migrate on every read: a migrated bundle saved again is unchanged."""
    files = {
        "flow.json": dumps(
            {
                "nodes": [{"id": "a"}, {"id": "b"}],
                "edges": [
                    {"id": "e", "source": "a", "target": "b", "sourceHandle": "out", "targetHandle": "in"}
                ],
            }
        ),
        "documentation.json": "{}",
    }
    once = bundle_to_files(files_to_bundle(files))
    assert bundle_to_files(files_to_bundle(once)) == once


def test_pre_format_python_contracts_keep_only_the_signature():
    contract = {
        "inputs": ["orders"],
        "outputs": ["result"],
        "parameters": [{"name": "limit", "type": "number", "python_type": "int", "label": "Limit"}],
        "label": "Split",
        "description": "Docstring",
        "blocks": [],
        "writes_external": False,
    }
    node = {"id": "split", "language": "python", "python_contract": contract}
    bundle = files_to_bundle({"flow.json": dumps({"nodes": [node], "edges": []}), "documentation.json": "{}"})
    assert bundle["flow"]["nodes"][0]["python_contract"] == {
        "inputs": ["orders"],
        "outputs": ["result"],
        "parameters": [{"name": "limit", "type": "number"}],
    }


@pytest.mark.parametrize(
    ("line", "migrated"),
    [
        ("-- @param region: text = EU", '-- @param region: text = "EU"'),
        ("-- @param region: text = 'EU west'", '-- @param region: text = "EU west"'),
        ("-- @param mode: choice(fast|safe) = fast", '-- @param mode: choice(fast|safe) = "fast"'),
        ("-- @param note: text = hello -- kept", '-- @param note: text = "hello -- kept"'),
        # Not text the earlier grammar read: validation reports it.
        ("-- @param limit: number = ten", "-- @param limit: number = ten"),
        ('-- @param region: text = "EU"', '-- @param region: text = "EU"'),
    ],
)
def test_pre_format_text_defaults_are_written_in_json(line, migrated):
    """Releases before format 1 read a default that was not JSON as text."""
    sql = f"{line}\r\n-- @output result\r\nSELECT 1 AS x\r\n"
    files = {
        "flow.json": dumps({"nodes": [{"id": "a"}, {"id": "b", "template": "shared"}], "edges": []}),
        "documentation.json": "{}",
        "nodes/a.sql": sql,
        "templates/shared.sql": sql,
    }
    bundle = files_to_bundle(files)
    expected = sql.replace(line, migrated)
    assert (bundle["node_sql"]["nodes/a.sql"], bundle["templates"]["shared"]) == (expected, expected)
    if line != "-- @param limit: number = ten":
        require_valid(files, "Invalid")
    # Files of format 1 are read as written.
    current = files_to_bundle(with_format(files, project_format.FORMAT))
    assert (current["node_sql"]["nodes/a.sql"], current["templates"]["shared"]) == (sql, sql)


@pytest.mark.parametrize("value", [project_format.FORMAT + 1, 99])
def test_a_project_in_a_newer_format_is_refused_with_a_clear_message(services, tmp_path, value):
    _, projects, _, _ = services
    worktree = projects.create("Newer", example_bundle(tmp_path / "input.csv"))
    snapshot = projects.snapshot(worktree["id"])
    newer = with_format(snapshot["files"], value)
    message = f"This project uses project format {value}, written by a newer Duckpad release"

    with pytest.raises(Problem, match=message) as raised:
        files_to_bundle(newer)
    assert raised.value.detail[0]["code"] == "project_format"

    # Pull and merge reviews refuse it before integration.
    with pytest.raises(Problem, match="Fix incoming project definitions") as raised:
        require_valid(newer, "Fix incoming project definitions before integration")
    assert raised.value.detail[0]["message"].startswith(message)

    # A ZIP export of the newer project cannot be imported.
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        for name, text in newer.items():
            output.writestr(name, text)
    archive.seek(0)
    with pytest.raises(Problem, match=message):
        archive_bundle(read_archive(archive))

    # A save never writes a newer project's files, nor a proposal in a newer format.
    with pytest.raises(Problem, match=message):
        projects.write(worktree["id"], snapshot["revision"], newer)
    write(worktree["path"], {"flow.json": newer["flow.json"]})
    refused = projects.snapshot(worktree["id"])
    assert refused["bundle"] is None
    assert refused["diagnostics"][0]["code"] == "project_format"
    with pytest.raises(Problem, match=message):
        projects.write(worktree["id"], refused["revision"], snapshot["files"])
    assert projects.snapshot(worktree["id"])["files"]["flow.json"] == newer["flow.json"]


@pytest.mark.parametrize("value", [0, -1, "1", 1.0, True, None])
def test_a_malformed_format_is_a_file_error(value):
    with pytest.raises(Problem, match="format must be a positive integer"):
        files_to_bundle({"flow.json": dumps({"format": value, "nodes": [], "edges": []})})


def test_unknown_fields_are_kept_with_a_warning(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Unknown", example_bundle(tmp_path / "input.csv"))
    snapshot = projects.snapshot(worktree["id"])
    flow = json.loads(snapshot["files"]["flow.json"])
    flow["nodes"][0]["skip_rows_where"] = "amount < 0"
    flow["layout"] = {"direction": "LR"}
    views = {"filter:result": [{"name": "Recent", "rows": 10, "pinned": True}]}
    write(worktree["path"], {"flow.json": dumps(flow), "views.json": dumps(views)})

    snapshot = projects.snapshot(worktree["id"])
    assert snapshot["bundle"] is not None
    assert not snapshot["diagnostics"]
    node = flow["nodes"][0]["id"]
    assert {warning["message"] for warning in snapshot["warnings"]} == {
        "document: unknown field 'layout', kept as written",
        "nodes.0: unknown field 'skip_rows_where', kept as written",
        "view 'Recent' of filter:result: unknown field 'pinned', kept as written",
    }
    assert {warning["severity"] for warning in snapshot["warnings"]} == {"warning"}

    # A save from the interface keeps what this release does not know.
    bundle = snapshot["bundle"]
    bundle["documentation"].setdefault("nodes", {})[node] = "Described after the warning"
    projects.write(worktree["id"], snapshot["revision"], bundle_to_files(bundle))
    files = projects.snapshot(worktree["id"], committed=True)["files"]
    saved = json.loads(files["flow.json"])
    assert saved["nodes"][0]["skip_rows_where"] == "amount < 0"
    assert saved["layout"] == {"direction": "LR"}
    assert json.loads(files["views.json"]) == views


def test_documentation_shape_errors_leave_the_project_runnable(services, tmp_path):
    _, projects, _, _ = services
    worktree = projects.create("Described", example_bundle(tmp_path / "input.csv"))
    snapshot = projects.snapshot(worktree["id"])
    documentation = {
        "nodes": {"filter": {"text": "A richer value"}, "source": "Orders"},
        "columns": {"filter:result": "not an object"},
    }
    write(worktree["path"], {"documentation.json": dumps(documentation)})

    snapshot = projects.snapshot(worktree["id"])
    assert snapshot["bundle"] is not None
    assert {d["code"] for d in snapshot["diagnostics"]} == {"documentation"}
    assert snapshot["bundle"]["documentation"]["nodes"]["filter"] == {"text": "A richer value"}

    # Other saves keep the file as written, and a missing file is an empty documentation.
    bundle = snapshot["bundle"]
    bundle["flow"]["name"] = "Renamed"
    projects.write(worktree["id"], snapshot["revision"], bundle_to_files(bundle))
    saved = projects.snapshot(worktree["id"], committed=True)["files"]
    assert json.loads(saved["documentation.json"]) == documentation
    without = {name: text for name, text in saved.items() if name != "documentation.json"}
    assert files_to_bundle(without)["documentation"] == {}


def test_component_documentation_errors_and_origins_leave_the_project_runnable(services, tmp_path):
    _, projects, _, _ = services
    grouped, instance = group(example_bundle(tmp_path / "input.csv"), ["filter"], "Qualifying orders")
    component = grouped["flow"]["nodes"][-1]["component"]
    assert grouped["flow"]["nodes"][-1]["id"] == instance
    worktree = projects.create("Grouped", grouped)
    files = projects.snapshot(worktree["id"])["files"]
    definition = json.loads(files[f"components/{component}.json"])
    # Imported definitions record where they came from; a later release may describe richer values.
    definition["origin"] = {"project": "elsewhere", "component": "shared"}
    definition["documentation"] = {"nodes": {"filter": {"text": "rich"}}, "unknown": True}
    write(worktree["path"], {f"components/{component}.json": dumps(definition)})

    snapshot = projects.snapshot(worktree["id"])
    assert snapshot["bundle"] is not None, snapshot["diagnostics"]
    assert [(d["file"], d["code"]) for d in snapshot["diagnostics"]] == [
        (f"components/{component}.json", "documentation")
    ]
    assert snapshot["diagnostics"][0]["message"].startswith("documentation.nodes.filter:")
    assert [w["message"] for w in snapshot["warnings"]] == []

    # A documentation section of the wrong shape is reported, never carried into a new group.
    bundle = snapshot["bundle"]
    bundle["documentation"]["nodes"] = "not an object"
    regrouped, _ = group(bundle, ["source"], "Sources")
    assert regrouped["documentation"]["nodes"] == "not an object"


def test_pruned_column_documentation_keeps_entries_this_release_cannot_read(services, tmp_path):
    _, projects, _, _ = services
    bundle = example_bundle(tmp_path / "input.csv")
    bundle["documentation"]["columns"] = {
        "filter:result": {"amount": "Gross", "region": {"text": "rich"}, "gone": "x"}
    }
    worktree = projects.create("Pruned", bundle)["id"]
    projects.prune_column_documentation(
        worktree, "filter", {"result": ["id", "region", "amount"]}, lambda _: True
    )
    columns = json.loads(projects.snapshot(worktree, committed=True)["files"]["documentation.json"])[
        "columns"
    ]
    assert columns == {"filter:result": {"amount": "Gross", "region": {"text": "rich"}}}


def test_tool_directives_are_comments():
    template = parse_template(
        "-- @x-owner finance\n-- @x-review-by 2027-01-01\n-- @output result\nSELECT 1 AS one;\n"
    )
    assert template["outputs"] == ["result"]
    with pytest.raises(Problem, match="Unknown template directive: @owner"):
        parse_template("-- @owner finance\nSELECT 1;\n")
