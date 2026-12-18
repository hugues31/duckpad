"""Measure what run-time lineage capture costs, node by node, on a twelve-node pipeline.

One process measures one variant with eight DuckDB threads. Alternate variants
and revisions across processes, selecting a revision's `src` with PYTHONPATH:

    python scripts/benchmark_lineage_capture.py on --rows 10000000
    python scripts/benchmark_lineage_capture.py off --rows 10000000

`off` runs every node without lineage capture. The script warms the pipeline
once, then prints one JSON line per timed run with the duration and the CPU
time of each node. Nodes run one at a time, so the CPU time this process and
its SQL worker use while a node runs, DuckDB threads included, is that node's.
It varies less than durations when other processes share the machine.
A last line gives the retained DuckDB memory, the memory each node's results
retain, the latency of Origin for one cell per node, and of Impact for one
row of each set-operation input. Node memory is measured by dropping its
relations at the end, so it excludes relations created by tracing.
"""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path

import psutil

import duckpad.execution.nodes as nodes
from duckpad.row_impact import trace
from duckpad.services import Services
from duckpad.util import qi

SQL = {
    "facts": "-- @output result\nSELECT i AS id, (i % 1000)::INT AS k, (i//16)::INT AS region, (i%2)::INT AS category, (i%37)::INT AS amount, (i%7)::INT AS qty FROM range({rows}) t(i)",
    "dim": "-- @output result\nSELECT i::INT AS k, 'name_' || i AS name FROM range(1000) t(i)",
    "joined": "-- @input facts\n-- @input dim\n-- @output result\nSELECT f.id, f.region, f.category, f.amount, d.name FROM {{ facts }} f JOIN {{ dim }} d ON f.k = d.k WHERE f.qty > 0",
    "grouped": "-- @input joined\n-- @output result\nSELECT name, sum(amount) AS total, count(*) AS n FROM {{ joined }} GROUP BY name",
    "dedup": "-- @input joined\n-- @output result\nSELECT * FROM {{ joined }} QUALIFY row_number() OVER (PARTITION BY region ORDER BY amount DESC) = 1",
    "a": "-- @input facts\n-- @output result\nSELECT region, amount FROM {{ facts }} WHERE id % 3 <> 0",
    "b": "-- @input facts\n-- @output result\nSELECT region, amount FROM {{ facts }} WHERE id % 5 <> 0",
    "stacked": "-- @input a\n-- @input b\n-- @output result\nSELECT * FROM {{ a }} UNION ALL SELECT * FROM {{ b }}",
    "common": "-- @input a\n-- @input b\n-- @output result\nSELECT * FROM {{ a }} INTERSECT ALL SELECT * FROM {{ b }}",
    "remaining": "-- @input a\n-- @input b\n-- @output result\nSELECT * FROM {{ a }} EXCEPT ALL SELECT * FROM {{ b }}",
    "wide": "-- @input facts\n-- @output result\nSELECT * FROM (SELECT region, category, amount FROM {{ facts }}) PIVOT (sum(amount*2) AS total, first(amount ORDER BY amount) AS sample FOR category IN (0,1))",
    "long": "-- @input facts\n-- @output result\nSELECT * FROM (SELECT region, category, amount FROM {{ facts }}) UNPIVOT (v FOR field IN (COLUMNS(* EXCLUDE (region))))",
}
EDGES = [
    ("facts", "joined"),
    ("dim", "joined"),
    ("joined", "grouped"),
    ("joined", "dedup"),
    ("facts", "a"),
    ("facts", "b"),
    *((source, target) for target in ("stacked", "common", "remaining") for source in ("a", "b")),
    ("facts", "wide"),
    ("facts", "long"),
]
# The explained column of each non-source node.
CELLS = {
    "joined": "amount",
    "grouped": "total",
    "dedup": "amount",
    "a": "amount",
    "b": "amount",
    "stacked": "amount",
    "common": "amount",
    "remaining": "amount",
    "wide": "1_sample",
    "long": "v",
}


CHOICE_QUERIES = {
    "distinct_on": "SELECT DISTINCT ON (k) k, v FROM {{ facts }} ORDER BY k, v",
    "any_value": "SELECT k, any_value(v) AS v FROM {{ facts }} GROUP BY k",
    "top_one": "SELECT k, arg_max(v,k,1) AS v FROM {{ facts }} GROUP BY k",
    "page": "SELECT v FROM {{ facts }} ORDER BY k LIMIT 17",
    "scalar": "SELECT (SELECT v FROM {{ facts }} ORDER BY k LIMIT 1) AS v FROM {{ seed }}",
    "sample": "SELECT v FROM {{ facts }} USING SAMPLE reservoir(17 ROWS) REPEATABLE (42)",
}


def cpu_time(processes):
    """User and system CPU seconds of processes, DuckDB threads included."""
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except psutil.NoSuchProcess:
            continue
        total += times.user + times.system
    return total


def record_cpu(executor, processes, seconds):
    """Wrap NodeExecutor.run_node to add the CPU time of each node to `seconds`."""
    original = executor.run_node

    def run_node(self, execution, key):
        started = cpu_time(processes)
        try:
            return original(self, execution, key)
        finally:
            seconds[key] = cpu_time(processes) - started

    executor.run_node = run_node


def uninstrumented(original):
    def plan(cursor, statement, dependencies, instrument=True, compose=None):
        return original(cursor, statement, dependencies, instrument=False, compose=None)

    return plan


def memory(db):
    return db.execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0] / 2**20


def retained_by_node(context, nodes):
    """Measure retained allocations after releasing each node in reverse dependency order."""
    db = context.db
    node_memory = {}
    for node in reversed(list(nodes)):
        relations = [
            d for d in list(context.datasets.values()) if d.node == node and not d.id.startswith("trace_")
        ]
        before = memory(db)
        for data in relations:
            db.execute(f"DROP VIEW IF EXISTS {qi(data.table)}")
            kind = "VIEW" if data.relation.endswith(("_projection", "_disk")) else "TABLE"
            db.execute(f"DROP {kind} IF EXISTS {qi(data.relation)}")
        node_memory[node] = before - memory(db)
    return node_memory


def benchmark(instance, variant, rows, repeats, choices=False, *, workers_only=False):
    queries, edges, cells, impact_nodes = SQL, EDGES, CELLS, ("a", "b")
    if choices:
        queries = {
            "facts": "-- @output result\nSELECT (i%1024)::INT AS k, nullif((i%8)::INT,0) AS v FROM range({rows}) t(i)",
            "seed": "-- @output result\nSELECT 1 AS id",
            **{
                name: "-- @input facts\n"
                + ("-- @input seed\n" if name == "scalar" else "")
                + "-- @output result\n"
                + query
                for name, query in CHOICE_QUERIES.items()
            },
        }
        edges = [("facts", n) for n in CHOICE_QUERIES] + [("seed", "scalar")]
        cells = dict.fromkeys(CHOICE_QUERIES, "v")
        impact_nodes = ("facts",)
    benchmark_pipeline(
        instance, variant, rows, repeats, queries, edges, cells, impact_nodes, workers_only=workers_only
    )


def benchmark_pipeline(
    instance, variant, rows, repeats, queries, edges, cells, impact_nodes, *, workers_only=False
):
    # SQL runs in a worker process: listing processes scans /proc, so list them once.
    processes = [psutil.Process()]
    cpu = {}
    node_processes = [] if workers_only else processes
    record_cpu(nodes.NodeExecutor, node_processes, cpu)
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    worktree = instance.projects.create(
        "Capture cost",
        {
            "flow": {
                "nodes": [{"id": n} for n in queries],
                "edges": [
                    {
                        "id": f"{s}-{t}",
                        "source": s,
                        "source_handle": "result",
                        "target": t,
                        "target_handle": s,
                    }
                    for s, t in edges
                ],
            },
            "node_sql": {f"nodes/{n}.sql": q.replace("{rows}", str(rows)) for n, q in queries.items()},
        },
    )["id"]

    def run_pipeline():
        cpu.clear()
        started, processed = time.perf_counter(), cpu_time(processes)
        run = engine.launch(worktree, "dev")["id"]
        for worker in threading.enumerate():
            if worker.name == run:
                worker.join()
        seconds, processed = time.perf_counter() - started, cpu_time(processes) - processed
        record = instance.store.get("run", run)
        assert record["status"] == "success", record
        return seconds, processed, {node: state.get("duration") for node, state in record["nodes"].items()}

    run_pipeline()
    processes.extend(processes[0].children(recursive=True))
    if workers_only:
        node_processes.extend(processes[1:])
    for iteration in range(repeats):
        worker_start = cpu_time(processes[1:])
        seconds, processed, durations = run_pipeline()
        print(
            json.dumps(
                {
                    "variant": variant,
                    "rows": rows,
                    "kind": "run",
                    "iteration": iteration,
                    "run_s": seconds,
                    "cpu_s": processed,
                    "worker_cpu_s": cpu_time(processes[1:]) - worker_start,
                    "nodes": durations,
                    "nodes_cpu": dict(cpu),
                }
            ),
            flush=True,
        )

    context = engine.context(worktree, "dev")
    db = context.db
    assert db.execute("SELECT current_setting('threads')").fetchone() == (8,)
    retained = memory(db)
    hidden, origins, impacts = {}, {}, {}
    for node, column in cells.items():
        data = context.outputs[node]["result"]
        types = {row[0]: row[1] for row in db.execute(f"DESCRIBE {qi(data.relation)}").fetchall()}
        hidden[node] = sorted(types[w["column"]] for w in data.witnesses.values() if w["column"] != "rowid")
        hidden[node].extend(types[w["position"]] for w in data.witnesses.values() if w.get("position"))
        hidden[node].extend(types[n] for n in getattr(data, "volatile_branches", {}).values())
        hidden[node].extend(types[n] for fields in getattr(data, "volatile_values", ()) for n in fields if n)
        started = time.perf_counter()
        result = instance.lineage.explain(worktree, "dev", data.id, data.count // 2, column)
        origins[node] = {"s": time.perf_counter() - started, "complete": result["complete"]}
    for node in impact_nodes:
        data = context.outputs[node]["result"]
        started = time.perf_counter()
        result = trace(engine, worktree, "dev", data.id, data.count // 2)
        impacts[node] = {
            "s": time.perf_counter() - started,
            "complete": result["complete"],
            "states": {step["node"]: step["state"] for step in result["steps"]},
            "totals": {step["node"]: step.get("total", 0) for step in result["steps"]},
            "page_sizes": {step["node"]: len(step.get("rows", [])) for step in result["steps"]},
        }
    node_memory = retained_by_node(context, queries)
    print(
        json.dumps(
            {
                "variant": variant,
                "rows": rows,
                "kind": "state",
                "retained_mib": retained,
                "node_mib": node_memory,
                "witnesses": hidden,
                "origin": origins,
                "impact": impacts,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("capture", choices=["on", "off"])
    parser.add_argument("--rows", type=int, default=10_000_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--variant", help="Label of the measured revision, for the output records.")
    parser.add_argument("--choices", action="store_true", help="Measure the SQL choice fixtures.")
    parser.add_argument(
        "--workers-only", action="store_true", help="Attribute only child-process CPU to each node."
    )
    args = parser.parse_args()
    if args.capture == "off":
        nodes.plan_materialization = uninstrumented(nodes.plan_materialization)
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            benchmark(
                services,
                args.variant or args.capture,
                args.rows,
                args.repeats,
                args.choices,
                workers_only=args.workers_only,
            )
        finally:
            services.close()
