"""Show where a run of the Northstar example spends its time, by node and by activity.

    python scripts/benchmark_run.py --orders 10000000
    python scripts/benchmark_run.py --tour --output run.json

One process opens an instance as a server does: metadata database on disk,
isolated SQL worker and project file watcher. It creates the Northstar example,
writes `--orders` orders for a tenth as many customers, runs the flow
`--warmups` times, then times `--runs` complete runs. `--tour` adds the
Preparation tour component and its fifteen nodes. `--no-capture` runs every
node without lineage capture.

Each timed run reports its duration, the CPU time of this process and of the
SQL worker, the worker's peak memory, and two tables of seconds by node and
activity: elapsed time and CPU time. The script prints both tables for the run
of median duration and writes every run to `--output`.

Activities of the SQL worker (elapsed time of the call; CPU time of the worker
and of the call in this process):

    read       CREATE TABLE AS of a node without input
    compute    CREATE TABLE AS of the other nodes
    plan       schemas, row identifiers and settings read to plan lineage capture
    count      row counts of the results
    view       public views and their schemas
    tests      data tests
    messages   message blocks
    export     statements that write outside Duckpad, and their download copy
    drop       results of the previous run
    other      cursors and remaining worker calls

Activities of this process (elapsed time and CPU time of the run thread, outside
worker calls):

    journal    run record written to the metadata database
    docs       documentation of columns that a result no longer has
    publish    check that a result still matches the project files
    compile    template rendering
    python     everything else, including waits for locks held by other threads

Durations vary with the other processes of the machine; CPU times vary less.
The journal waits for the disk that holds `--home`: use the kind of disk a
server would. Select another revision's `src` with PYTHONPATH to compare two
revisions on the same data. To see the Python frames behind an activity, record
this process with a sampling profiler such as py-spy.
"""

import argparse
import json
import statistics
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

import duckdb
import psutil

import duckpad.execution.nodes as nodes
from duckpad import sandbox
from duckpad.auth import Auth
from duckpad.bundle import bundle_to_files
from duckpad.example import create_example
from duckpad.execution.journal import RunJournal
from duckpad.execution.publication import Publication
from duckpad.services import Services

WORKER = ("read", "compute", "plan", "count", "view", "tests", "messages", "export", "drop", "other")
PROCESS = ("journal", "docs", "publish", "compile", "python")
# The activity of the time a traced function spends outside the calls it makes.
OWN = {
    "node": "python",
    "journal": "journal",
    "docs": "docs",
    "publish": "publish",
    "compile": "compile",
    "tests": "tests",
    "messages": "messages",
    "export": "export",
    "retire": "drop",
}
NAMES = [
    "Juniper Studio",
    "Atlas Bikes",
    "Cedar & Co",
    "Northwind Labs",
    "Lumen Books",
    "Harbor Supply",
    "Willow Market",
    "Fieldwork",
    "Paper Plane",
    "Summit Goods",
    "Olive Workshop",
    "Bluebird Design",
]


def write_samples(folder, orders):
    """The dev samples of `example.write_samples`, with `orders` orders and a tenth as many customers."""
    customers = max(12, orders // 10)
    names = "[" + ", ".join("'" + name.replace("'", "''") + "'" for name in NAMES) + "]"
    with duckdb.connect() as db:
        db.execute(
            f"""COPY (
                SELECT i AS order_id, ((i - 1) % {customers}) + 1 AS customer_id,
                       '2026-10-' || lpad((((i - 1) % 24) + 1)::VARCHAR, 2, '0') AS order_date,
                       (25 + (i * 37) % 475)::BIGINT AS amount,
                       CASE WHEN i % 9 = 0 THEN 'refunded' ELSE 'paid' END AS status,
                       ['Web', 'Retail', 'Partner'][(i % 3) + 1] AS channel
                FROM range(1, {orders} + 1) t(i)
            ) TO '{folder / "orders.csv"}' (FORMAT CSV, HEADER TRUE)"""
        )
        db.execute(
            f"""COPY (
                SELECT i::INTEGER AS customer_id,
                       CASE WHEN i <= 12 THEN {names}[i] ELSE 'Customer ' || i END AS customer_name,
                       ['North', 'South', 'East', 'West'][((i - 1) % 4) + 1] AS region,
                       CASE WHEN i % 3 = 0 THEN 'Business' ELSE 'Consumer' END AS segment
                FROM range(1, {customers} + 1) t(i)
            ) TO '{folder / "customers.parquet"}' (FORMAT PARQUET)"""
        )


def statement_activity(query, reads):
    text = query.lstrip().upper()
    if text.startswith("CREATE TABLE"):
        return "read" if reads else "compute"
    if text.startswith(("CREATE VIEW", "ALTER TABLE")):
        return "view"
    if text.startswith("DROP"):
        return "drop"
    if text.startswith("COPY"):
        return "export"
    if text.startswith("DESCRIBE") or "MAX(ROWID)" in text or "CURRENT_SETTING" in text:
        return "plan"
    if text.startswith("SELECT COUNT(*) FROM"):
        return "count"
    return "other"


class Tracer:
    """Attribute the time of each run thread to the node and the activity it works on."""

    def __init__(self):
        self.local = threading.local()
        self.lock = threading.Lock()
        self.seconds, self.cpu, self.statements = Counter(), Counter(), []

    def clear(self):
        with self.lock:
            self.seconds.clear()
            self.cpu.clear()
            self.statements.clear()

    def add(self, node, activity, seconds, cpu, query=None):
        with self.lock:
            self.seconds[node, activity] += seconds
            self.cpu[node, activity] += cpu
            if query is not None:
                self.statements.append(
                    {
                        "node": node,
                        "activity": activity,
                        "seconds": seconds,
                        "cpu_seconds": cpu,
                        "sql": " ".join(query.split())[:300],
                    }
                )

    def trace(self, owner, name, label):
        original = getattr(owner, name)
        tracer = self

        def traced(*args, **kwargs):
            stack = tracer.local.__dict__.setdefault("stack", [])
            if label == "node":
                execution, key = args[1], args[2]
                tracer.local.node = (key, not execution.nodes[key]["parsed"]["inputs"])
            elif not stack:
                # Outside a node: preparation and the end of the run.
                return original(*args, **kwargs)
            frame = {"label": label, "inner_seconds": 0.0, "inner_cpu": 0.0}
            stack.append(frame)
            worker, before = None, None
            if label == "call":
                worker = psutil.Process(args[0].process.pid)
                before = worker.cpu_times()
            started, cpu = time.perf_counter(), time.thread_time()
            try:
                return original(*args, **kwargs)
            finally:
                seconds, cpu = time.perf_counter() - started, time.thread_time() - cpu
                stack.pop()
                if stack:
                    stack[-1]["inner_seconds"] += seconds
                    stack[-1]["inner_cpu"] += cpu
                node, reads = tracer.local.node
                if label == "call":
                    after = worker.cpu_times()
                    cpu += after.user + after.system - before.user - before.system
                    operation = args[1] if len(args) > 1 else kwargs.get("operation")
                    query = kwargs.get("query") if operation == "execute" else None
                    activity = next(
                        (
                            OWN[f["label"]]
                            for f in stack
                            if f["label"] in ("tests", "messages", "export", "retire")
                        ),
                        statement_activity(query, reads) if query else "other",
                    )
                    tracer.add(node, activity, seconds, cpu, query)
                else:
                    tracer.add(node, OWN[label], seconds - frame["inner_seconds"], cpu - frame["inner_cpu"])

        setattr(owner, name, traced)

    def install(self):
        self.trace(nodes.NodeExecutor, "run_node", "node")
        self.trace(sandbox.Database, "call", "call")
        self.trace(RunJournal, "persist", "journal")
        self.trace(Publication, "prune_documentation", "docs")
        self.trace(Publication, "publish", "publish")
        self.trace(Publication, "retire", "retire")
        self.trace(nodes.NodeExecutor, "export", "export")
        self.trace(nodes, "compile_node", "compile")
        self.trace(nodes, "execute_test", "tests")
        self.trace(nodes, "execute_messages", "messages")

    def table(self, values, order):
        activities = [a for a in (*WORKER, *PROCESS) if any(values.get((n, a)) for n in order)]
        rows = {node: {a: round(values.get((node, a), 0.0), 4) for a in activities} for node in order}
        return activities, rows


def uninstrumented(original):
    def plan(cursor, statement, dependencies, instrument=True, compose=None):
        return original(cursor, statement, dependencies, instrument=False, compose=None)

    return plan


def cpu_time(processes):
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except psutil.NoSuchProcess:
            continue
        total += times.user + times.system
    return total


def resident(processes):
    total = 0
    for process in processes:
        try:
            total += process.memory_info().rss
        except psutil.NoSuchProcess:
            continue
    return total / 2**20


def add_tour(projects, worktree):
    snapshot = projects.snapshot(worktree)
    bundle = snapshot["bundle"]
    bundle["flow"]["nodes"].append(
        {
            "id": "tour",
            "component": "preparation_tour",
            "label": "Preparation tour",
            "params": {},
            "position": {"x": 0, "y": 800},
        }
    )
    projects.write(worktree, snapshot["revision"], bundle_to_files(bundle))


def timed_run(instance, tracer, worktree, workers):
    tracer.clear()
    peak, done = [0.0], threading.Event()

    def sample():
        while not done.wait(0.25):
            peak[0] = max(peak[0], resident(workers))

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    started, process, worker = time.perf_counter(), time.process_time(), cpu_time(workers)
    run = instance.engine.launch(worktree, "dev")["id"]
    for thread in threading.enumerate():
        if thread.name == run:
            thread.join()
    seconds = time.perf_counter() - started
    process, worker = time.process_time() - process, cpu_time(workers) - worker
    done.set()
    sampler.join()
    record = instance.store.get("run", run)
    assert record["status"] == "success", record
    order = sorted(record["nodes"], key=lambda key: record["nodes"][key]["started"])
    activities, elapsed = tracer.table(tracer.seconds, order)
    _, cpu = tracer.table(tracer.cpu, order)
    return {
        "seconds": round(seconds, 3),
        "process_cpu_seconds": round(process, 3),
        "worker_cpu_seconds": round(worker, 3),
        "worker_peak_mib": round(max(peak[0], resident(workers))),
        "worker_retained_mib": round(resident(workers)),
        "rows": {
            key: {port: output.get("count") for port, output in state.get("outputs", {}).items()}
            for key, state in record["nodes"].items()
        },
        "activities": activities,
        "node_seconds": elapsed,
        "node_cpu_seconds": cpu,
        "slowest_statements": sorted(tracer.statements, key=lambda s: -s["cpu_seconds"])[:10],
    }


def print_table(title, activities, rows):
    totals = {a: sum(row[a] for row in rows.values()) for a in activities}
    total = sum(totals.values()) or 1.0
    width = max(len(node) for node in rows) + 2
    print(f"\n{title}")
    print("node".ljust(width) + "".join(a.rjust(10) for a in (*activities, "total")))
    for node, row in rows.items():
        print(
            node.ljust(width) + "".join(f"{row[a]:10.2f}" for a in activities) + f"{sum(row.values()):10.2f}"
        )
    print("total".ljust(width) + "".join(f"{totals[a]:10.2f}" for a in activities) + f"{total:10.2f}")
    print("share %".ljust(width) + "".join(f"{100 * totals[a] / total:10.1f}" for a in activities))


def benchmark(instance, args):
    tracer = Tracer()
    tracer.install()
    instance.projects.start_watcher()
    # The isolated worker reads the sample data through the grants of a project and its creator.
    Auth(instance.store)
    tree = instance.engine.access.create(
        {"id": "admin"},
        lambda grant: create_example(instance.projects, instance.catalog, None, grant),
        sample=True,
    )
    worktree = tree["id"]
    if args.tour:
        add_tour(instance.projects, worktree)
    samples = instance.store.paths.resources(tree["project"]) / "sample" / "dev"
    if args.orders != 120:
        write_samples(samples, args.orders)
    runs = []
    workers = []
    for index in range(args.warmups + args.runs):
        result = timed_run(instance, tracer, worktree, workers)
        # The SQL worker starts with the first run.
        workers = psutil.Process().children(recursive=True)
        if index >= args.warmups:
            runs.append(result)
            print(
                f"run {len(runs)}: {result['seconds']:.2f} s, process CPU {result['process_cpu_seconds']:.2f} s,"
                f" worker CPU {result['worker_cpu_seconds']:.2f} s, worker peak {result['worker_peak_mib']} MiB",
                flush=True,
            )
    median = sorted(runs, key=lambda run: run["seconds"])[len(runs) // 2]
    print_table("Elapsed seconds, run of median duration", median["activities"], median["node_seconds"])
    print_table("CPU seconds, run of median duration", median["activities"], median["node_cpu_seconds"])
    return {
        "orders": args.orders,
        "orders_csv_mib": round((samples / "orders.csv").stat().st_size / 2**20, 1),
        "tour": args.tour,
        "capture": not args.no_capture,
        "median_seconds": statistics.median(run["seconds"] for run in runs),
        "median_process_cpu_seconds": statistics.median(run["process_cpu_seconds"] for run in runs),
        "median_worker_cpu_seconds": statistics.median(run["worker_cpu_seconds"] for run in runs),
        "runs": runs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--orders", type=int, default=120, help="Rows of the orders source.")
    parser.add_argument("--tour", action="store_true", help="Add the Preparation tour component.")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--no-capture", action="store_true", help="Run every node without lineage capture.")
    parser.add_argument("--home", type=Path, help="Folder that receives the temporary instance.")
    parser.add_argument("--output", type=Path, help="JSON report of every timed run.")
    args = parser.parse_args()
    if args.runs < 1 or args.warmups < 1:
        # The SQL worker starts with the first run, which also loads its extensions.
        parser.error("--runs and --warmups must be at least 1")
    if args.home:
        args.home.mkdir(parents=True, exist_ok=True)
    if args.no_capture:
        nodes.plan_materialization = uninstrumented(nodes.plan_materialization)
    with tempfile.TemporaryDirectory(dir=args.home, prefix="duckpad-benchmark-") as directory:
        services = Services.open(Path(directory) / "instance")
        try:
            report = benchmark(services, args)
        finally:
            services.close()
    if args.output:
        args.output.write_text(json.dumps(report, indent=1), encoding="utf-8")
