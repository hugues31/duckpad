"""Documentation is kept unless no result has the column anymore, and edits to it stay made."""

from helpers import wait_run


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
