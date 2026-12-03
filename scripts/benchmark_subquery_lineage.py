"""Measure nested SQL and filtering joins, following one output cell back to its source."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import psutil
from benchmark_lineage_capture import benchmark_pipeline, cpu_time

from duckpad.execution.nodes import NodeExecutor
from duckpad.row_impact import trace
from duckpad.services import Services
from duckpad.util import qi

QUERIES = {
    **{
        kind: f"SELECT a.k AS v FROM {{{{ input }}}} a {kind.upper()} JOIN {{{{ input }}}} b "
        "ON a.id=b.id AND b.id%2=0"
        for kind in ("semi", "anti")
    },
    "expansion": "SELECT payload.*, r.slot FROM {{ input }} CROSS JOIN range(2) r(slot)",
    "cte": "WITH c AS (SELECT k FROM {{ input }} WHERE id%5=0) SELECT v FROM (SELECT k+1 AS v FROM c) d",
    "scalar": "SELECT (SELECT sum(b.k) FROM {{ input }} b WHERE b.bucket=a.bucket) AS v "
    "FROM {{ input }} a WHERE a.id%5=0",
    # Joins and windows are retained as stage tables, not as views over the input.
    "join": "WITH j AS (SELECT a.id, a.k, b.bucket FROM {{ input }} a JOIN {{ input }} b ON a.id=b.id) "
    "SELECT k, count(*) AS n, sum(bucket) AS v FROM j GROUP BY k",
    "window": "WITH r AS (SELECT id, k, row_number() OVER (PARTITION BY k ORDER BY id) AS rn "
    "FROM {{ input }}) SELECT id AS v, k FROM r WHERE rn <= 3",
}
OUTPUT_ROWS = {
    "semi": lambda rows: (rows + 1) // 2,
    "anti": lambda rows: rows // 2,
    "expansion": lambda rows: 2 * rows,
    "cte": lambda rows: (rows + 4) // 5,
    "scalar": lambda rows: (rows + 4) // 5,
    "join": lambda rows: min(rows, 37),
    "window": lambda rows: sum(min(3, (rows - k + 36) // 37) for k in range(min(rows, 37))),
}


def benchmark_volatile(instance, rows):
    fields = {
        "draws": "SELECT k + random() AS v, uuid() AS token, now() AS stamp",
        "comparison": "SELECT random() < 2 AS v",
        "three": "SELECT random() < 2 AS v, random() < 1 AS a, random() < 0 AS b",
        "branch": "SELECT CASE WHEN random() < 0.5 THEN k ELSE id END AS v",
        "ordering": "SELECT k AS v",
        "predicate": "SELECT k AS v",
        "grouped": "SELECT k, sum(random()) AS v",
    }
    clauses = {
        "ordering": " ORDER BY random() LIMIT 37",
        "predicate": " WHERE id % 2 = 0 AND (id = 0 OR random() < 0.5)",
        "grouped": " GROUP BY k",
    }
    queries = {
        "facts": "-- @output result\nSELECT i AS id, (i%37)::INT AS k FROM range({rows}) t(i)",
        **{
            node: "-- @input facts\n-- @output result\n"
            + select
            + " FROM {{ facts }}"
            + clauses.get(node, "")
            for node, select in fields.items()
        },
    }
    benchmark_pipeline(
        instance,
        "volatile",
        rows,
        1,
        queries,
        [("facts", n) for n in fields],
        dict.fromkeys(fields, "v"),
        ["facts"],
        workers_only=True,
    )


def benchmark(instance, rows, case):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    fields = "i AS id, (i%37)::INT AS k"
    if case == "expansion":
        fields = "{'v': (i%37)::INT} AS payload"
    if case in {"scalar", "join"}:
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
    cpu = {}
    original = NodeExecutor.run_node

    def timed_node(executor, execution, key):
        process = psutil.Process()
        processes = [process, *process.children(recursive=True)]
        start = cpu_time(processes)
        original(executor, execution, key)
        cpu[key] = cpu_time(processes) - start

    for _ in range(2):
        start = time.perf_counter()
        with patch.object(NodeExecutor, "run_node", timed_node):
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
    assert output.count == OUTPUT_ROWS[case](rows)
    retained = db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
    witness_bytes = 0
    for data in context.datasets.values():
        # An aligned projection reads its witness from its own rowid and stores none.
        private = [w["column"] for w in data.witnesses.values() if w["column"] != "rowid"]
        private.extend(name for fields in getattr(data, "volatile_values", ()) for name in fields if name)
        if private and data.row_span is None:
            types = dict(r[:2] for r in db.execute(f"DESCRIBE {qi(data.relation)}").fetchall())
            widths = {"INTEGER": 4, "BIGINT": 8, "DOUBLE": 8}
            witness_bytes += data.count * sum(widths[types[name]] for name in private)
    start = time.perf_counter()
    cell = (output.id, output.count // 2, "v")
    while context.datasets[cell[0]].node != "source":
        result = instance.lineage.explain(worktree, "dev", *cell)
        if not result["complete"] or result["kind"] == "source":
            break
        assert result["total"] >= 1
        ref = result["contributions"][0]
        cell = (ref["dataset"], ref["row"], ref["column"])
    origin = time.perf_counter() - start if context.datasets[cell[0]].node == "source" else None
    start = time.perf_counter()
    impact = trace(engine, worktree, "dev", context.outputs["source"]["result"].id, 0)
    return {
        "case": case,
        "rows": rows,
        "run_s": seconds,
        "node_cpu_s": cpu["nested"],
        "origin_s": origin,
        "impact_s": time.perf_counter() - start if impact["complete"] else None,
        "retained_mib": retained / 2**20,
        "witness_bytes": witness_bytes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--case", choices=[*QUERIES, "volatile"], default="cte")
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            if args.case == "volatile":
                benchmark_volatile(services, args.rows)
            else:
                print(json.dumps(benchmark(services, args.rows, args.case)))
        finally:
            services.close()
