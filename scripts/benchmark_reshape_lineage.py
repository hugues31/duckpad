"""Benchmark one revision of the native PIVOT/UNPIVOT pipeline with eight threads."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

import psutil
from benchmark_lineage_capture import cpu_time, retained_by_node

from duckpad.services import Services
from duckpad.util import qi


def benchmark(instance, rows):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    queries = {
        "wide": "SELECT * FROM {{ sales }} PIVOT (sum(amount*2) AS total, first(amount ORDER BY amount) AS sample FOR category IN (0,1))",
        "axes": "PIVOT {{ sales }} ON category, (amount % 3) USING median(amount) GROUP BY region",
        "long": "SELECT * FROM {{ sales }} UNPIVOT (v FOR field IN (COLUMNS(* EXCLUDE (region))))",
    }
    worktree = instance.projects.create(
        "SQL reshapes",
        {
            "flow": {
                "nodes": [{"id": n} for n in ["sales", *queries]],
                "edges": [
                    {
                        "id": n,
                        "source": "sales",
                        "source_handle": "result",
                        "target": n,
                        "target_handle": "sales",
                    }
                    for n in queries
                ],
            },
            "node_sql": {
                "nodes/sales.sql": f"-- @output result\nSELECT (i//16)::INT AS region,(i%2)::INT AS category,(i%37)::INT AS amount FROM range({rows}) t(i)"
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
        assert instance.store.get("run", run)["status"] == "success"
        return seconds

    run_pipeline()
    workers = psutil.Process().children(recursive=True)
    started_cpu = cpu_time(workers)
    seconds = run_pipeline()
    worker_cpu = cpu_time(workers) - started_cpu
    context = engine.context(worktree, "dev")
    assert context.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    memory = context.db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    timings = {}
    witness = {}
    for node, column, expected in [
        ("wide", "0_total", (rows + 15) // 16),
        ("wide", "1_sample", (rows + 15) // 16),
        ("axes", "0_0", (rows + 15) // 16),
        ("long", "v", 2 * rows),
    ]:
        data = context.outputs[node]["result"]
        assert data.count == expected
        types = {c[0]: c[1] for c in context.db.execute(f"DESCRIBE {qi(data.relation)}").fetchall()}
        widths = {"INTEGER": 4, "BIGINT": 8}
        witness[node] = data.count * sum(widths[types[w["column"]]] for w in data.witnesses.values())
        start = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", data.id, data.count // 2, column)
        timings[column] = time.perf_counter() - start if result["complete"] else None
    return {
        "rows": rows,
        "run_s": seconds,
        "worker_cpu_s": worker_cpu,
        "node_mib": retained_by_node(context, ["sales", *queries]),
        "origin_s": timings,
        "retained_mib": memory / 2**20,
        "witness_bytes": witness,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows)), flush=True)
        finally:
            services.close()
