"""Measure grouped node CPU, witness storage, Value Origin and Row Impact with eight threads."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import psutil
from benchmark_lineage_capture import cpu_time

from duckpad.execution.nodes import NodeExecutor
from duckpad.row_impact import trace
from duckpad.services import Services
from duckpad.util import qi

SALES = """SELECT i AS id, (i%37)::INT AS amount, (i%4)::INT AS category,
    (i%5000)::INT AS customer, (i//50000)::INT AS day FROM range({rows}) t(i)"""
SELECTORS = (
    "arg_max(amount,id) AS winner, first(amount ORDER BY id DESC) AS latest, arg_max(amount,id,3) AS top3"
)
QUERIES = {
    "rollup": """SELECT region, category, {mask} sum(amount) AS total, count(DISTINCT (amount,category)) AS pairs
        FROM {{ sales }} GROUP BY ROLLUP(region,category)""",
    "group": "SELECT customer, day, sum(amount) AS total FROM {{ sales }} GROUP BY customer,day",
    "cube": "SELECT customer, day, sum(amount) AS total FROM {{ sales }} GROUP BY CUBE(customer,day)",
    "joined-cube": """SELECT s.customer,s.day,sum(s.amount) AS total FROM {{ sales }} s
        JOIN {{ dim }} d ON s.customer=d.customer WHERE d.active GROUP BY CUBE(s.customer,s.day)""",
    "selectors": "SELECT " + SELECTORS + " FROM {{ sales }}",
    "grouped-selectors": "SELECT category, " + SELECTORS + " FROM {{ sales }} GROUP BY category",
}
WIDTHS = {"UTINYINT": 1, "USMALLINT": 2, "INTEGER": 4, "UINTEGER": 4, "BIGINT": 8, "UBIGINT": 8}


def benchmark(instance, rows, project_mask, case="rollup"):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    mask = "grouping_id(region, category) AS mask," if project_mask else ""
    query = QUERIES[case].replace("{mask}", mask)
    source = SALES
    if case == "rollup":
        source = "SELECT (i//1024)::INT AS region,(i%4)::INT AS category,(i%37)::INT AS amount FROM range({rows}) t(i)"
    inputs = {"sales": source.replace("{rows}", str(rows))}
    if case == "joined-cube":
        inputs["dim"] = "SELECT i::INT AS customer, i%50<>0 AS active FROM range(5000) t(i)"
    worktree = instance.projects.create(
        "Grouped sales",
        {
            "flow": {
                "nodes": [{"id": n} for n in [*inputs, "totals"]],
                "edges": [
                    {"id": n, "source": n, "source_handle": "result", "target": "totals", "target_handle": n}
                    for n in inputs
                ],
            },
            "node_sql": {f"nodes/{n}.sql": "-- @output result\n" + stmt for n, stmt in inputs.items()}
            | {
                "nodes/totals.sql": "".join(f"-- @input {n}\n" for n in inputs)
                + "-- @output result\n"
                + query
            },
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
    process = psutil.Process()
    processes = [process, *process.children(recursive=True)]
    original = NodeExecutor.run_node
    cpu = {}

    def timed_node(executor, execution, key):
        start = cpu_time(processes)
        original(executor, execution, key)
        cpu[key] = cpu_time(processes) - start

    with patch.object(NodeExecutor, "run_node", timed_node):
        seconds = run_pipeline()
    context = engine.context(worktree, "dev")
    assert context.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    memory = context.db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    data = context.outputs["totals"]["result"]
    fields = {c[0]: c[1] for c in context.db.execute(f"DESCRIBE {qi(data.relation)}").fetchall()}
    public = {data.stored(c["name"]) for c in data.columns}
    witness = data.count * sum(WIDTHS[fields[n]] for n in data.groups.values() if n not in public)
    if case == "rollup":
        regions, remainder = divmod(rows, 1024)
        assert data.count == 5 * regions + min(4, remainder) + bool(remainder) + 1
        cells = [
            ("detail", f"category=0 AND region={rows // 2048}", "pairs"),
            ("subtotal", f"category IS NULL AND region={rows // 2048}", "total"),
            ("grand_total", "region IS NULL AND category IS NULL", "total"),
        ]
    elif case.endswith("selectors"):
        cells = [(c, "TRUE", c) for c in ("winner", "latest", "top3")]
    else:
        cells = [("detail", "customer=1 AND day=0", "total")]
    timings = {}
    for label, condition, column in cells:
        row = context.db.execute(
            f"SELECT rowid FROM {qi(data.relation)} WHERE {condition} LIMIT 1"
        ).fetchone()[0]
        start = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", data.id, row, column)
        timings[label] = time.perf_counter() - start if result["complete"] else None
    parent, index = ("dim", 1) if case == "joined-cube" else ("sales", rows // 2)
    start = time.perf_counter()
    impact = trace(engine, worktree, "dev", context.outputs[parent]["result"].id, index)
    return {
        "case": case,
        "rows": rows,
        "project_mask": project_mask,
        "run_s": seconds,
        "node_cpu_s": cpu["totals"],
        "origin_s": timings,
        "impact_s": time.perf_counter() - start if impact["complete"] else None,
        "output_rows": data.count,
        "retained_mib": memory / 2**20,
        "witness_bytes": witness,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--case", choices=QUERIES, default="rollup")
    parser.add_argument(
        "--project-mask", action="store_true", help="Include GROUPING_ID in the ROLLUP output."
    )
    args = parser.parse_args()
    if args.rows < 2:
        parser.error("--rows must be at least 2")
    if args.project_mask and args.case != "rollup":
        parser.error("--project-mask requires the rollup case")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows, args.project_mask, args.case)), flush=True)
        finally:
            services.close()
