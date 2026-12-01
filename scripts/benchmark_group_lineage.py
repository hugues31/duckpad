"""Benchmark one revision of a ROLLUP and distinct-tuple pipeline with eight threads."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

from duckpad.services import Services
from duckpad.util import qi


def benchmark(instance, rows, project_mask):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    mask_column = "grouping_id(region, category) AS mask," if project_mask else ""
    queries = {
        "totals": f"""SELECT region, category, {mask_column}
            sum(amount) AS total, count(DISTINCT (amount,category)) AS pairs
            FROM {{{{ sales }}}} GROUP BY ROLLUP(region,category)""",
    }
    worktree = instance.projects.create(
        "Grouped sales",
        {
            "flow": {
                "nodes": [{"id": n} for n in ["sales", *queries]],
                "edges": [
                    {
                        "id": n,
                        "source": "sales",
                        "sourceHandle": "result",
                        "target": n,
                        "targetHandle": "sales",
                    }
                    for n in queries
                ],
            },
            "node_sql": {
                "nodes/sales.sql": f"-- @output result\nSELECT (i//1024)::INT AS region,(i%4)::INT AS category,(i%37)::INT AS amount FROM range({rows}) t(i)"
            }
            | {f"nodes/{n}.sql": "-- @input sales\n-- @output result\n" + q for n, q in queries.items()},
        },
    )["id"]

    def run_pipeline():
        start = time.perf_counter()
        run = engine.launch(worktree, "dev")["id"]
        for worker in threading.enumerate():
            if worker.name == run:
                worker.join()
        seconds = time.perf_counter() - start
        completed = instance.store.get("run", run)
        assert completed["status"] == "success", completed["nodes"]
        return seconds

    run_pipeline()
    seconds = run_pipeline()
    context = engine.context(worktree, "dev")
    assert context.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    memory = context.db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    timings = {}
    data = context.outputs["totals"]["result"]
    regions, remainder = divmod(rows, 1024)
    assert data.count == 5 * regions + min(4, remainder) + bool(remainder) + 1
    fields = {c[0]: c[1] for c in context.db.execute(f"DESCRIBE {qi(data.relation)}").fetchall()}
    widths = {"INTEGER": 4, "BIGINT": 8}
    public = {data.stored(c["name"]) for c in data.columns}
    witness = data.count * sum(widths[fields[n]] for n in data.groups.values() if n not in public)
    for label, condition, column in (
        ("detail", "category=0 AND region=?", "pairs"),
        ("subtotal", "category IS NULL AND region=?", "total"),
        ("grand_total", "region IS NULL AND category IS NULL", "total"),
    ):
        row = context.db.execute(
            f"SELECT rowid FROM {qi(data.relation)} WHERE {condition}",
            [rows // 2048] if "?" in condition else [],
        ).fetchone()[0]
        start = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", data.id, row, column)
        timings[label] = time.perf_counter() - start if result["complete"] else None
    return {
        "rows": rows,
        "project_mask": project_mask,
        "run_s": seconds,
        "origin_s": timings,
        "retained_mib": memory / 2**20,
        "witness_bytes": witness,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument(
        "--project-mask", action="store_true", help="Include GROUPING_ID in the public output."
    )
    args = parser.parse_args()
    if args.rows < 2:
        parser.error("--rows must be at least 2")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows, args.project_mask)), flush=True)
        finally:
            services.close()
