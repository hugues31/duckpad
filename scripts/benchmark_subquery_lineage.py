"""Measure nested SQL pipelines and follow one cell through each stage to its source."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

from duckpad.row_impact import trace
from duckpad.services import Services
from duckpad.util import qi

QUERIES = {
    "cte": "WITH c AS (SELECT k FROM {{ input }} WHERE id%5=0) SELECT v FROM (SELECT k+1 AS v FROM c) d",
    "scalar": "SELECT (SELECT sum(b.k) FROM {{ input }} b WHERE b.bucket=a.bucket) AS v "
    "FROM {{ input }} a WHERE a.id%5=0",
}


def benchmark(instance, rows, case):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    fields = "i AS id, (i%37)::INT AS k"
    if case == "scalar":
        fields += ", (i%100003)::INT AS bucket"
    worktree = instance.projects.create(
        "Nested occurrences",
        {
            "flow": {
                "nodes": [{"id": name} for name in ("source", "nested")],
                "edges": [
                    {
                        "id": "edge",
                        "source": "source",
                        "target": "nested",
                        "sourceHandle": "result",
                        "targetHandle": "input",
                    }
                ],
            },
            "node_sql": {
                "nodes/source.sql": f"-- @output result\nSELECT {fields} FROM range({rows}) t(i)",
                "nodes/nested.sql": "-- @input input\n-- @output result\n" + QUERIES[case],
            },
        },
    )["id"]
    for _ in range(2):
        start = time.perf_counter()
        run = engine.launch(worktree, "dev")["id"]
        for worker in threading.enumerate():
            if worker.name == run:
                worker.join()
        seconds = time.perf_counter() - start
        assert instance.store.get("run", run)["status"] == "success"
    context = engine.context(worktree, "dev")
    db = context.db
    assert db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    output = context.outputs["nested"]["result"]
    assert output.count == (rows + 4) // 5
    retained = db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    witness_bytes = 0
    for data in context.datasets.values():
        if data.witnesses and data.row_span is None:
            types = dict(r[:2] for r in db.execute(f"DESCRIBE {qi(data.relation)}").fetchall())
            witness_bytes += data.count * sum(
                {"INTEGER": 4, "BIGINT": 8}[types[w["column"]]] for w in data.witnesses.values()
            )
    start = time.perf_counter()
    cell = (output.id, output.count // 2, "v")
    while context.datasets[cell[0]].node != "source":
        result = instance.lineage.explain(worktree, "dev", *cell)
        if not result["complete"]:
            break
        assert result["total"] >= 1
        ref = result["contributions"][0]
        cell = (ref["dataset"], ref["row"], ref["column"])
    origin = time.perf_counter() - start if result["complete"] else None
    start = time.perf_counter()
    impact = trace(engine, worktree, "dev", context.outputs["source"]["result"].id, 0)
    return {
        "case": case,
        "rows": rows,
        "run_s": seconds,
        "origin_s": origin,
        "impact_s": time.perf_counter() - start if impact["complete"] else None,
        "retained_mib": retained / 2**20,
        "witness_bytes": witness_bytes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--case", choices=QUERIES, default="cte")
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            print(json.dumps(benchmark(services, args.rows, args.case)))
        finally:
            services.close()
