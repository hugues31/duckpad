"""Measure nested SQL and filtering joins, following one output cell back to its source."""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import duckdb
import psutil
from benchmark_lineage_capture import benchmark_pipeline, cpu_time, memory, record_cpu, retained_by_node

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


def benchmark_expansions(instance, inputs, factor):
    # Each source emits exactly factor elements. Use values with few distinct
    # list contents so the correlated table function can share its native plan.
    projections = {
        "position": "SELECT unnest([k, id]) AS v FROM {{ facts }}",
        "side_by_side": f"SELECT unnest(range({factor})) AS slot, unnest([k]) AS v FROM {{{{ facts }}}}",
        "grouped": f"SELECT id, list(x) AS v FROM {{{{ facts }}}}, unnest(range(k, k+{factor})) t(x) GROUP BY id",
    }
    queries = {
        "facts": f"-- @output result\nSELECT i::INTEGER AS id, (i%37)::INTEGER AS k FROM range({inputs}) t(i)",
        **{name: "-- @input facts\n-- @output result\n" + text for name, text in projections.items()},
    }
    benchmark_pipeline(
        instance,
        f"expansion-x{factor}",
        inputs,
        1,
        queries,
        [("facts", n) for n in projections],
        dict.fromkeys(projections, "v"),
        ["facts"],
        workers_only=True,
    )


def profile_expansion(outputs, factor):
    with duckdb.connect(config={"threads": 8}) as db:
        db.execute(
            f"CREATE TABLE facts AS SELECT range(i%37, i%37+{factor}) AS xs FROM range(?) t(i)",
            [outputs // factor],
        )
        vector = f"(SELECT list(pos::SMALLINT ORDER BY pos) FROM range({factor}) WITH ORDINALITY t(i,pos))"
        shapes = {
            "ordinal_vector": f"SELECT unnest(xs) AS v, unnest(list_slice({vector}, 1, len(xs))) AS pos FROM facts",
            "lateral": "SELECT v, pos::SMALLINT AS pos FROM facts, unnest(xs) WITH ORDINALITY u(v,pos)",
        }
        for label, query in shapes.items():
            db.execute("CREATE TEMP TABLE warm AS " + query)
            db.execute("DROP TABLE warm")
            _, raw = db.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) CREATE TEMP TABLE result AS " + query
            ).fetchone()
            profile = json.loads(raw)["query"]
            print(
                json.dumps(
                    {
                        "case": label,
                        "outputs": outputs,
                        "factor": factor,
                        "cpu_s": profile["cpu_time"],
                        "seconds": profile["total_time"],
                    }
                ),
                flush=True,
            )
            db.execute("DROP TABLE result")


def benchmark_membership(instance, rows):
    inner_rows = max(1, rows // 10)
    queries = {
        "facts": f"-- @output result\nSELECT i::INTEGER AS id, (i % {inner_rows})::INTEGER AS k FROM range({rows}) t(i)",
        "keys": f"-- @output result\nSELECT i::INTEGER AS k FROM range({inner_rows}) t(i)",
        "member": "-- @input facts\n-- @input keys\n-- @output result\n"
        "SELECT a.id, a.k IN (SELECT b.k FROM {{ keys }} b) AS member FROM {{ facts }} a",
    }
    benchmark_pipeline(
        instance,
        "membership",
        rows,
        1,
        queries,
        [("facts", "member"), ("keys", "member")],
        {"member": "member"},
        ["facts", "keys"],
        workers_only=True,
    )


def benchmark_lateral(instance, rows):
    size = max(1, rows // 10)
    queries = {
        "facts": f"-- @output result\nSELECT i::INTEGER id, (i%{size})::INTEGER k FROM range({rows}) t(i)",
        "other": f"-- @output result\nSELECT (i//3)::INTEGER k, (i%3)::INTEGER v FROM range({size}) t(i)",
        "page": "-- @input facts\n-- @input other\n-- @output result\n"
        "SELECT a.id,l.v FROM {{ facts }} a LEFT JOIN LATERAL "
        "(SELECT v FROM {{ other }} b WHERE b.k=a.k ORDER BY v LIMIT 2) l ON TRUE",
        "total": "-- @input facts\n-- @input other\n-- @output result\n"
        "SELECT a.id,l.v FROM {{ facts }} a CROSS JOIN LATERAL "
        "(SELECT sum(v) AS v FROM {{ other }} b WHERE b.k=a.k) l",
    }
    benchmark_pipeline(
        instance,
        "lateral",
        rows,
        1,
        queries,
        [(source, target) for source in ("facts", "other") for target in ("page", "total")],
        {"page": "v", "total": "v"},
        ["facts", "other"],
        workers_only=True,
    )


def profile_membership(rows):
    with duckdb.connect() as db:
        db.execute("SET threads=8")
        size = max(1, rows // 10)
        db.execute("CREATE TABLE keys AS SELECT i::INTEGER k FROM range(?) t(i)", [size])
        db.execute(
            "CREATE TABLE facts AS SELECT i::INTEGER id, (i%?)::INTEGER k FROM range(?) t(i)", [size, rows]
        )
        mark = "SELECT id, k IN (SELECT k FROM keys) AS member"
        queries = {
            "native": mark + " FROM facts",
            "outer_identity": mark + ", rowid::INTEGER AS outer_id FROM facts",
            "grouped_keys": "SELECT id, CASE WHEN hits.n IS NOT NULL THEN TRUE "
            "WHEN stats.n=0 THEN FALSE WHEN a.k IS NULL OR stats.has_null THEN NULL ELSE FALSE END member, "
            "a.rowid::INTEGER AS outer_id FROM facts a LEFT JOIN "
            "(SELECT k, count(*) n FROM keys GROUP BY k) hits ON a.k=hits.k "
            "CROSS JOIN (SELECT count(*) n, count(*)<>count(k) has_null FROM keys) stats",
        }
        for label, query in queries.items():
            db.execute("CREATE TEMP TABLE warm AS " + query)
            db.execute("DROP TABLE warm")
            _, profile = db.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) CREATE TEMP TABLE result AS " + query
            ).fetchone()
            profile = json.loads(profile)

            def operators(node):
                for child in node.get("children", []):
                    yield [child["name"], child.get("extra_info", {}).get("Join Type")]
                    yield from operators(child)

            print(
                json.dumps(
                    {
                        "case": label,
                        "rows": rows,
                        "seconds": profile["query"]["total_time"],
                        "cpu_s": profile["query"]["cpu_time"],
                        "operators": list(operators({"children": profile["operator"]})),
                    }
                )
            )
            db.execute("DROP TABLE result")


def benchmark_survivors(rows):
    """Measure the extra parent identities for 32 replacements of every key."""
    results = []
    for capture in (False, True):
        with duckdb.connect() as db:
            db.execute("SET threads=8")
            db.execute(
                "CREATE TABLE level_0 AS SELECT i::INTEGER AS k, 0 AS depth FROM range(?) t(i)", [rows]
            )
            start = memory(db)
            witness = ", rowid::INTEGER AS parent_id" if capture else ""
            for depth in range(1, 33):
                db.execute(
                    f"CREATE TABLE level_{depth} AS SELECT ((k::BIGINT + 1) % ?)::INTEGER AS k, "
                    f"depth + 1 AS depth{witness} FROM level_{depth - 1}",
                    [rows],
                )
            assert db.execute("SELECT count(*), min(depth), max(depth) FROM level_32").fetchone() == (
                rows,
                32,
                32,
            )
            results.append(memory(db) - start)
            if capture:
                native = db.execute(
                    "WITH RECURSIVE r(k,depth) USING KEY(k) AS (SELECT * FROM level_0 UNION "
                    "SELECT ((k::BIGINT+1)%?)::INTEGER,depth+1 FROM r WHERE depth<32) "
                    "SELECT count(*) FROM (SELECT * FROM r EXCEPT ALL SELECT k,depth FROM level_32)",
                    [rows],
                ).fetchone()
                assert native == (0,)

    print(
        json.dumps(
            {
                "case": "survivors",
                "rows": rows,
                "iterations": 32,
                "levels_mib": results[0],
                "levels_with_witness_mib": results[1],
                "extra_mib": results[1] - results[0],
                "witness_bytes": rows * 32 * 4,
            }
        )
    )


RECURSIONS = {
    # Every key is replaced in each of 31 iterations: the seed and 31 levels of `rows` rows.
    "recursion-key": (
        "SELECT i::INT AS k, 0 AS depth FROM range({rows}) t(i)",
        "WITH RECURSIVE r(k, depth) USING KEY (k) AS (SELECT k, depth FROM {{ input }} UNION "
        "SELECT ((k::BIGINT + 1) % {rows})::INT, depth + 1 FROM r WHERE depth < 31) SELECT k, depth AS v FROM r",
    ),
    # The same iterations under UNION ALL, which main already captures: the cost reference.
    "recursion-all": (
        "SELECT i::INT AS k, 0 AS depth FROM range({rows}) t(i)",
        "WITH RECURSIVE r(k, depth) AS (SELECT k, depth FROM {{ input }} UNION ALL "
        "SELECT ((k::BIGINT + 1) % {rows})::INT, depth + 1 FROM r WHERE depth < 31) SELECT k, depth AS v FROM r",
    ),
    # Breadth-first reachability along two out-edges per node, from 1,000 nodes.
    "recursion-walk": (
        "SELECT i::INT AS src, ((i * 2 + 1) % {rows})::INT AS dst FROM range({rows}) t(i) UNION ALL "
        "SELECT i::INT, ((i * 3 + 7) % {rows})::INT FROM range({rows}) t(i)",
        "WITH RECURSIVE g(n) AS (SELECT src FROM {{ input }} WHERE src < 1000 UNION "
        "SELECT e.dst FROM g JOIN {{ input }} e ON e.src = g.n) SELECT n AS v FROM g",
    ),
}


def benchmark_recursion(instance, rows, case):
    """Node CPU, retained memory and the full Origin chain of a recursive CTE."""
    source, recursive = RECURSIONS[case]
    cpu = {}
    processes = [psutil.Process()]
    record_cpu(NodeExecutor, processes, cpu)
    engine = instance.engine
    engine.configure_sql_resources({"threads": 8})
    worktree = instance.projects.create(
        "Recursive survivors",
        {
            "flow": {
                "nodes": [{"id": "source"}, {"id": "recursive"}],
                "edges": [
                    {
                        "id": "edge",
                        "source": "source",
                        "source_handle": "result",
                        "target": "recursive",
                        "target_handle": "input",
                    }
                ],
            },
            "node_sql": {
                "nodes/source.sql": "-- @output result\n" + source.replace("{rows}", str(rows)),
                "nodes/recursive.sql": "-- @input input\n-- @output result\n"
                + recursive.replace("{rows}", str(rows)),
            },
        },
    )["id"]
    for iteration in range(2):
        cpu.clear()
        started = time.perf_counter()
        run = engine.launch(worktree, "dev")["id"]
        for worker in threading.enumerate():
            if worker.name == run:
                worker.join()
        seconds = time.perf_counter() - started
        assert instance.store.get("run", run)["status"] == "success"
        if not iteration:
            # SQL runs in worker processes, listed once after they start.
            processes.extend(processes[0].children(recursive=True))
    context = engine.context(worktree, "dev")
    output = context.outputs["recursive"]["result"]
    stages = [d for d in context.datasets.values() if d.node == "recursive" and d.id != output.id]
    started = time.perf_counter()
    cell, hops = (output.id, output.count // 2, "v"), 0
    while context.datasets[cell[0]].node != "source":
        result = instance.lineage.explain(worktree, "dev", *cell)
        if not result["complete"] or not result["contributions"]:
            break
        ref = result["contributions"][0]
        cell, hops = (ref["dataset"], ref["row"], ref["column"]), hops + 1
    complete = context.datasets[cell[0]].node == "source"
    origin = time.perf_counter() - started
    started = time.perf_counter()
    impact = trace(engine, worktree, "dev", context.outputs["source"]["result"].id, 0)
    impact_s = time.perf_counter() - started
    retained = retained_by_node(context, ["source", "recursive"])
    return {
        "case": case,
        "rows": rows,
        "run_s": seconds,
        "node_cpu_s": cpu["recursive"],
        "output_rows": output.count,
        "stages": len(stages),
        "stage_rows": sum(d.count for d in stages if d.row_span is None),
        "origin_s": origin if complete else None,
        "origin_hops": hops,
        "impact_s": impact_s if impact["complete"] else None,
        "impact_rows": impact["steps"][0].get("total", 0) if impact["complete"] else None,
        "retained_mib": retained,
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
                        "source_handle": "result",
                        "target_handle": "input",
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
    parser.add_argument(
        "--factor", type=int, choices=[1, 10], help="Run the position, zipped and grouped expansion fixtures."
    )
    parser.add_argument(
        "--case",
        choices=[
            *QUERIES,
            *RECURSIONS,
            "volatile",
            "membership",
            "membership-plan",
            "lateral",
            "expansion-plan",
            "survivors",
        ],
        default="cte",
    )
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    if args.case == "expansion-plan":
        profile_expansion(args.rows, args.factor or 10)
        raise SystemExit
    if args.case == "membership-plan":
        profile_membership(args.rows)
        raise SystemExit
    if args.case == "survivors":
        benchmark_survivors(args.rows)
        raise SystemExit
    with tempfile.TemporaryDirectory() as directory:
        services = Services.open(Path(directory), isolated=False, enforce_access=False)
        try:
            if args.case == "expansion" and args.factor:
                benchmark_expansions(services, args.rows, args.factor)
            elif args.case == "volatile":
                benchmark_volatile(services, args.rows)
            elif args.case == "lateral":
                benchmark_lateral(services, args.rows)
            elif args.case == "membership":
                benchmark_membership(services, args.rows)
            elif args.case in RECURSIONS:
                print(json.dumps(benchmark_recursion(services, args.rows, args.case)))
            else:
                print(json.dumps(benchmark(services, args.rows, args.case)))
        finally:
            services.close()
