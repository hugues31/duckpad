"""Benchmark one revision of the QUALIFY and navigation window pipeline with eight threads."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

from duckpad.services import Services
from duckpad.util import qi


def benchmark(instance, rows, ties=False):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    order = "seq // 2" if ties else "seq"
    queries = {
        "ranked": f"""SELECT region, seq, rank() OVER w AS position,
            lag(amount IGNORE NULLS) OVER w AS previous
            FROM {{{{ sales }}}} WINDOW w AS (PARTITION BY region ORDER BY {order})
            QUALIFY position <= 2""",
    }
    worktree = instance.projects.create(
        "SQL windows",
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
                "nodes/sales.sql": f"-- @output result\nSELECT (i//32)::INT AS region,(i%32)::INT AS seq,(i%37)::INT AS amount FROM range({rows}) t(i)"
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
    data = context.outputs["ranked"]["result"]
    assert data.count == 2 * (rows // 32) + min(rows % 32, 2)
    fields = {c[0]: c[1] for c in context.db.execute(f"DESCRIBE {qi(data.relation)}").fetchall()}
    hidden = [w["column"] for w in data.witnesses.values()]
    hidden.extend(n for w in data.witnesses.values() for n in w.get("navigation", {}).values())
    widths = {"INTEGER": 4, "BIGINT": 8}
    witness = data.count * sum(widths[fields[n]] for n in hidden)
    row = context.db.execute(
        f"SELECT rowid FROM {qi(data.relation)} WHERE region=? AND seq=1", [rows // 64]
    ).fetchone()[0]
    for column in ("seq", "position", "previous"):
        start = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", data.id, row, column)
        timings[column] = time.perf_counter() - start if result["complete"] else None
    return {
        "rows": rows,
        "ties": ties,
        "run_s": seconds,
        "origin_s": timings,
        "retained_mib": memory / 2**20,
        "witness_bytes": witness,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--ties", action="store_true", help="Use two peers for each ordering key.")
    args = parser.parse_args()
    if args.rows < 2:
        parser.error("--rows must be at least 2")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows, args.ties)), flush=True)
        finally:
            services.close()
