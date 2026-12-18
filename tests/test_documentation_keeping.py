"""Documentation is kept unless no result has the column anymore, and edits to it stay made."""

import copy

from helpers import example_bundle, wait_run

from duckpad.bundle import bundle_to_files
from duckpad.components import group


def documented(projects, worktree):
    return projects.snapshot(worktree)["bundle"]["documentation"]["columns"]["orders:result"]


def test_a_run_keeps_the_descriptions_of_columns_another_environment_has(services, tmp_path):
    store, projects, catalog, engine = services
    for environment, header in (("dev", "id,amount"), ("prod", "id,amount,vat_rate")):
        (tmp_path / environment).mkdir()
        (tmp_path / environment / "orders.csv").write_text(
            f"{header}\n1,10{',0.2' * (environment == 'prod')}\n"
        )
    catalog.save(
        "connection",
        {
            "id": "files",
            "name": "Files",
            "connector": "folder",
            "environments": {env: {"root": str(tmp_path / env)} for env in ("dev", "prod")},
        },
        create=True,
    )
    bundle = {
        "flow": {
            "name": "Orders",
            "nodes": [
                {
                    "id": "orders",
                    "template": "orders",
                    "params": {"connection": "files", "file": "orders.csv"},
                }
            ],
            "edges": [],
        },
        "templates": {
            "orders": '-- @param connection: connection = ""\n-- @param file: file(connection)\n'
            "-- @output result\nSELECT * FROM read_csv({{ file }});"
        },
        "documentation": {
            "columns": {
                "orders:result": {"amount": "Order amount", "vat_rate": "VAT rate", "gone": "Removed"}
            }
        },
    }
    worktree = projects.create("Environments", bundle)["id"]
    production = wait_run(store, engine.launch(worktree, "prod"))
    assert production["status"] == "success"
    assert documented(projects, worktree) == {"amount": "Order amount", "vat_rate": "VAT rate"}
    # Production then ran other nodes many times, without this one.
    for index in range(120):
        later = {
            **production,
            "id": f"run_other_{index}",
            "started": f"9999-01-01T00:{index // 60:02d}:{index % 60:02d}Z",
        }
        store.put("run", later["id"], {**later, "nodes": {}})

    # The dev sample lacks vat_rate, which the production result still has.
    assert wait_run(store, engine.launch(worktree, "dev"))["status"] == "success"
    assert documented(projects, worktree) == {"amount": "Order amount", "vat_rate": "VAT rate"}

    # Once no environment's result has the column, its description goes.
    (tmp_path / "prod" / "orders.csv").write_text("id,amount\n1,10\n")
    assert wait_run(store, engine.launch(worktree, "prod"))["status"] == "success"
    assert documented(projects, worktree) == {"amount": "Order amount"}


def grouped_project(projects, tmp_path):
    """A project whose documented filter node was grouped into a component, with that instance path."""
    bundle = example_bundle(tmp_path / "docs.csv")
    bundle["documentation"] = {
        "nodes": {"filter": "Keep qualifying orders."},
        "columns": {"filter:result": {"amount": "Order amount.", "region": "Sales region."}},
    }
    worktree = projects.create("Documentation", bundle)["id"]
    snapshot = projects.snapshot(worktree)
    grouped, instance = group(snapshot["bundle"], ["filter"], "Qualifying orders")
    saved = projects.write(worktree, snapshot["revision"], bundle_to_files(grouped))
    return worktree, saved, instance


def save(projects, worktree, snapshot, change):
    bundle = copy.deepcopy(snapshot["bundle"])
    change(bundle)
    return projects.write(worktree, snapshot["revision"], bundle_to_files(bundle))


def test_a_description_cleared_inside_a_component_instance_stays_cleared(services, tmp_path):
    _, projects, _, _ = services
    worktree, saved, instance = grouped_project(projects, tmp_path)
    columns = instance + "::filter:result"
    node = instance + "::filter"

    def clear(bundle):
        # The interface deletes the key of a cleared description.
        del bundle["documentation"]["columns"][columns]["amount"]
        del bundle["documentation"]["nodes"][node]

    cleared = save(projects, worktree, saved, clear)
    assert cleared["bundle"]["documentation"]["columns"][columns] == {"region": "Sales region."}
    assert node not in cleared["bundle"]["documentation"]["nodes"]

    unrelated = save(projects, worktree, cleared, lambda b: b["flow"].update(description="Unrelated"))
    assert unrelated["bundle"]["documentation"]["columns"][columns] == {"region": "Sales region."}
    assert node not in unrelated["bundle"]["documentation"]["nodes"]


def test_descriptions_of_a_node_removed_from_a_component_do_not_come_back(services, tmp_path):
    _, projects, _, _ = services
    worktree, saved, instance = grouped_project(projects, tmp_path)
    definition = next(n["component"] for n in saved["bundle"]["flow"]["nodes"] if n["id"] == instance)

    def remove(bundle):
        component = bundle["components"][definition]
        component["nodes"] = [n for n in component["nodes"] if n["id"] != "filter"]
        component["edges"] = []
        component["outputs"] = {}
        component["inputs"] = {}

    removed = save(projects, worktree, saved, remove)
    unrelated = save(projects, worktree, removed, lambda b: b["flow"].update(description="Unrelated"))
    documentation = unrelated["bundle"]["documentation"]
    assert not [key for key in documentation["columns"] if key.startswith(instance + "::")]
    assert not [key for key in documentation["nodes"] if key.startswith(instance + "::")]

    # A new instance of the definition gets no description of the removed node either.
    added = save(
        projects,
        worktree,
        unrelated,
        lambda b: b["flow"]["nodes"].append({"id": "again", "component": definition, "params": {}}),
    )
    assert not [key for key in added["bundle"]["documentation"]["columns"] if key.startswith("again::")]


def test_a_new_component_instance_gets_its_definition_documentation(services, tmp_path):
    _, projects, _, _ = services
    worktree, saved, instance = grouped_project(projects, tmp_path)
    definition = next(n["component"] for n in saved["bundle"]["flow"]["nodes"] if n["id"] == instance)
    added = save(
        projects,
        worktree,
        saved,
        lambda b: b["flow"]["nodes"].append({"id": "again", "component": definition, "params": {}}),
    )
    assert added["bundle"]["documentation"]["columns"]["again::filter:result"] == {
        "amount": "Order amount.",
        "region": "Sales region.",
    }
    assert added["bundle"]["documentation"]["nodes"]["again::filter"] == "Keep qualifying orders."
