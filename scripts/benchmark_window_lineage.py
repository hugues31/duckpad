"""Benchmark one revision of the QUALIFY and navigation window pipeline with eight threads."""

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


def benchmark(instance, rows, ties=False, unbounded=False):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    order = "seq // 2" if ties else "seq"
    queries = {
        "ranked": f"""SELECT region, seq, rank() OVER w AS position,
            lag(amount IGNORE NULLS) OVER w AS previous
            FROM {{{{ sales }}}} WINDOW w AS (PARTITION BY region ORDER BY {order})
            QUALIFY position <= 2""",
        "framed": f"""SELECT region, seq, median(amount) OVER w AS midpoint,
            string_agg(seq::VARCHAR, ',') OVER w AS members
            FROM {{{{ sales }}}} WINDOW w AS (PARTITION BY region ORDER BY {order} ROWS 2 PRECEDING)""",
    }
    if unbounded:
        queries = {
            "wide": """SELECT list(region ORDER BY region DESC, seq DESC) OVER () AS members,
                string_agg(region::VARCHAR, ',' ORDER BY region DESC, seq DESC) OVER () AS joined
                FROM {{ sales }} LIMIT 1"""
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
                        "source_handle": "result",
                        "target": n,
                        "target_handle": "sales",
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
    workers = psutil.Process().children(recursive=True)
    started_cpu = cpu_time(workers)
    seconds = run_pipeline()
    worker_cpu = cpu_time(workers) - started_cpu
    context = engine.context(worktree, "dev")
    assert context.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    memory = context.db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    timings = {}
    if unbounded:
        data = context.outputs["wide"]["result"]
        source = context.outputs["sales"]["result"]
        expected = [
            r[0]
            for r in context.db.execute(
                f"SELECT rowid FROM {qi(source.relation)} ORDER BY region DESC, seq DESC LIMIT 5"
            ).fetchall()
        ]
        for column in ("members", "joined"):
            start = time.perf_counter()
            result = instance.lineage.explain(worktree, "dev", data.id, 0, column)
            timings[column] = time.perf_counter() - start if result["complete"] else None
            if result["complete"]:
                assert result["total"] == rows
                assert [v["row"] for v in result["contributions"]] == expected
        return {
            "rows": rows,
            "run_s": seconds,
            "worker_cpu_s": worker_cpu,
            "origin_s": timings,
            "retained_mib": memory / 2**20,
            "node_mib": retained_by_node(context, ["sales", "wide"]),
        }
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
    framed = context.outputs["framed"]["result"]
    frame_row = context.db.execute(
        f"SELECT rowid FROM {qi(framed.relation)} WHERE region=? AND seq=3", [rows // 64]
    ).fetchone()[0]
    positions = {
        v for w in framed.witnesses.values() for v in w.get("frame_orders", {}).values() if v != "unique"
    }
    frame_bytes = framed.count * 4 * len(positions)
    for column in ("midpoint", "members"):
        start = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", framed.id, frame_row, column)
        timings[column] = time.perf_counter() - start if result["complete"] else None
    return {
        "rows": rows,
        "ties": ties,
        "run_s": seconds,
        "worker_cpu_s": worker_cpu,
        "node_mib": retained_by_node(context, ["sales", *queries]),
        "origin_s": timings,
        "retained_mib": memory / 2**20,
        "ranked_witness_bytes": witness,
        "frame_order_bytes": frame_bytes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--ties", action="store_true", help="Use two peers for each ordering key.")
    parser.add_argument(
        "--unbounded", action="store_true", help="Page two ordered aggregates over the entire input."
    )
    args = parser.parse_args()
    if args.rows < 4:
        parser.error("--rows must be at least 4")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows, args.ties, args.unbounded)), flush=True)
        finally:
            services.close()
