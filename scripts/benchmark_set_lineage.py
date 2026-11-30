"""Measure complete pipeline runs and first cell origins for binary SQL set operations."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

from duckpad.services import Services

OPERATORS = {"united": "UNION BY NAME", "common": "INTERSECT ALL", "remaining": "EXCEPT ALL"}


def bundle(rows):
    inputs = {"lhs": 0, "rhs": rows // 4}
    statements = {
        f"nodes/{name}.sql": f"-- @output result\nSELECT i AS id, (i % 37)::INT AS bucket FROM range({start}, {start + rows // 2}) t(i)"
        for name, start in inputs.items()
    }
    for name, operator in OPERATORS.items():
        statements[f"nodes/{name}.sql"] = (
            "-- @input lhs\n-- @input rhs\n-- @output result\n"
            + "SELECT * FROM {{ lhs }} "
            + operator
            + " SELECT * FROM {{ rhs }}"
        )
    return {
        "flow": {
            "nodes": [{"id": name} for name in [*inputs, *OPERATORS]],
            "edges": [
                {
                    "id": name + source,
                    "source": source,
                    "target": name,
                    "sourceHandle": "result",
                    "targetHandle": source,
                }
                for name in OPERATORS
                for source in inputs
            ],
        },
        "node_sql": statements,
    }


def benchmark(instance, rows, repeats):
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    worktree = instance.projects.create("Set operations", bundle(rows))["id"]
    for iteration in range(repeats):
        started = time.perf_counter()
        run = engine.launch(worktree, "dev")["id"]
        for worker in threading.enumerate():
            if worker.name == run:
                worker.join(180)
                assert not worker.is_alive(), "Pipeline timed out"
        seconds = time.perf_counter() - started
        assert instance.store.get("run", run)["status"] == "success"
        context = engine.context(worktree, "dev")
        assert context.db.execute("SELECT current_setting('threads')").fetchone() == (8,)
        # Time all recomputations before tracing. Replaying supported operations
        # between runs would warm different pages on the two revisions.
        origins = {}
        memory = context.db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0]
        witness_bytes = 0
        for node, operator in OPERATORS.items():
            output = context.outputs[node]["result"]
            assert output.count == (3 * rows // 4 if node == "united" else rows // 4)
            witness_bytes += 8 * output.count * len(output.witnesses)
            if iteration + 1 < repeats:
                continue
            started = time.perf_counter()
            result = instance.lineage.explain(worktree, "dev", output.id, 0, "id")
            origins[operator] = time.perf_counter() - started if result["complete"] else None
        print(
            json.dumps(
                {
                    "rows": rows,
                    "iteration": iteration,
                    "run_s": seconds,
                    "origin_s": origins,
                    "retained_mib": memory / 2**20,
                    "witness_bytes": witness_bytes,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, nargs="+", default=[100_000, 1_000_000, 10_000_000])
    parser.add_argument("--repeats", type=int, default=4)
    args = parser.parse_args()
    if args.repeats < 1 or any(n < 4 or n % 4 for n in args.rows):
        parser.error("Use positive repeats and row counts divisible by four.")
    for size in args.rows:
        with tempfile.TemporaryDirectory() as directory:
            services = Services.open(Path(directory), isolated=False, enforce_access=False)
            try:
                benchmark(services, size, args.repeats)
            finally:
                services.close()
