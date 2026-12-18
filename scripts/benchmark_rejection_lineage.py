"""Benchmark one rejected occurrence against an unordered comparison input on eight threads."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

import psutil
from benchmark_lineage_capture import cpu_time, memory

from duckpad.row_impact import trace
from duckpad.services import Services
from duckpad.util import qi


def benchmark(instance, rows):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    statements = {
        "facts": f"SELECT ((i * 65537) % {rows})::INT AS k, (i % 7)::INT AS v FROM range({rows}) t(i)",
        "key": "SELECT 65537 AS k, 3 AS v",
        "comparison": f"SELECT {rows}::INT AS k, 40 AS v",
    }
    sources = {"equality": "key", "disjunction": "comparison"}
    sql = {f"nodes/{n}.sql": "-- @output result\n" + stmt for n, stmt in statements.items()}
    for node in sources:
        predicate = "p.k = f.k AND f.v > p.v" if node == "equality" else "p.k = f.k OR f.v = p.v"
        sql[f"nodes/{node}.sql"] = (
            "-- @input probe\n-- @input facts\n-- @output result\n"
            f"SELECT p.k FROM {{{{ probe }}}} p JOIN {{{{ facts }}}} f ON {predicate}"
        )
    sql["nodes/cte.sql"] = (
        "-- @input facts\n-- @output result\n"
        "WITH a AS NOT MATERIALIZED (SELECT k, v FROM {{ facts }} WHERE k % 10 = 0) SELECT k, v FROM a ORDER BY k"
    )
    edges = [(source, n, "probe") for n, source in sources.items()]
    edges.extend(("facts", n, "facts") for n in [*sources, "cte"])
    worktree = instance.projects.create(
        "Rejected occurrences",
        {
            "flow": {
                "nodes": [{"id": n} for n in [*statements, *sources, "cte"]],
                "edges": [
                    {"id": a + b, "source": a, "target": b, "source_handle": "result", "target_handle": port}
                    for a, b, port in edges
                ],
            },
            "node_sql": sql,
        },
    )["id"]

    def run():
        identity = engine.launch(worktree, "dev")["id"]
        next(thread for thread in threading.enumerate() if thread.name == identity).join()
        record = instance.store.get("run", identity)
        assert record["status"] == "success", record["nodes"]

    run()
    workers = psutil.Process().children(recursive=True)
    before = cpu_time(workers)
    run()
    measured = {"rows": rows, "worker_cpu_s": cpu_time(workers) - before}
    ctx = engine.context(worktree, "dev")
    assert ctx.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    measured["retained_mib"] = memory(ctx.db)
    cte = ctx.outputs["cte"]["result"]
    measured["cte_rows"] = cte.count
    types = dict(row[:2] for row in ctx.db.execute(f"DESCRIBE {qi(cte.relation)}").fetchall())
    measured["cte_witness_types"] = [types[w["column"]] for w in cte.witnesses.values()]
    for node, source in sources.items():
        assert ctx.outputs[node]["result"].count == 0
        data = ctx.outputs[source]["result"]
        start = time.perf_counter()
        result = trace(engine, worktree, "dev", data.id, 0)
        measured[node + "_s"] = time.perf_counter() - start
        measured[node + "_state"] = result["steps"][0]["state"]
    return measured


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10_000_000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows)))
        finally:
            services.close()
