"""Result statuses, paginated previews and compiled SQL of a worktree's nodes."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from .. import variables
from ..catalog import Catalog, redact
from ..components import expand, expand_for, in_subtree, missing_node
from ..datasets import Context, Dataset
from ..graph import connection_references, output_ports
from ..partition_filters import filter_statements
from ..partition_lineage import PartitionLineage
from ..partition_results import PartitionResults
from ..projects import Projects
from ..sqlast import sql
from ..store import Store
from ..templates import VARIABLE_REFERENCE
from ..trace.normalize import rename_tables
from ..types import Record, RunToken, SQLCursor
from ..util import Problem, clean, failure, now, qi
from .aggregates import Measure, aggregate_query
from .contexts import ContextPool, interrupt
from .samples import (
    READ_TIMEOUT,
    Sample,
    check_sample,
    column_types,
    reading,
    retained_rows,
    row_alias,
    sample_bindings,
    sample_condition,
    sample_order,
    sample_query,
)
from .statements import compile_node

MAX_PREVIEW_ROWS = 10_000
# Matching row counts kept for recent samples.
MAX_COUNTS = 256
# A search counts its matching rows in its page query up to this many retained rows: the count
# window holds one identity per matching row.
SINGLE_PASS_ROWS = 1_000_000
HISTOGRAM_BINS = 12
TOP_VALUES = 5
NUMERIC_TYPES = re.compile(
    r"(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|UHUGEINT|FLOAT|DOUBLE|DECIMAL.*)"
)
TEMPORAL_TYPES = re.compile(r"(DATE|TIMESTAMP.*)")
NESTED_TYPE = re.compile(r"(STRUCT|MAP|UNION)\(.*|.*\[\d*\]")
# SUMMARIZE estimates distinct values; counts at least this close to the row count are checked exactly.
UNIQUE_ESTIMATE = 0.95


# What a run record captured for its Log tab and history, which its progress does not need.
CAPTURED_RUN_FIELDS = (
    "connections",
    "definitions",
    "node_sql",
    "components",
    "flow",
    "variable_declarations",
)


def active_run(run: Record | None) -> Record | None:
    """The run in progress as the polled statuses carry it.

    Captured definitions, the statements of each node and the columns of its outputs grow
    with wide schemas; the run record keeps them for the Log tab and history.
    """
    if run is None:
        return None
    summary = {key: value for key, value in run.items() if key not in CAPTURED_RUN_FIELDS}
    if "nodes" in run:
        summary["nodes"] = {node: active_node(state) for node, state in run["nodes"].items()}
    return summary


def active_node(state: Record) -> Record:
    summary = {key: value for key, value in state.items() if key != "statements"}
    if "outputs" in state:
        summary["outputs"] = {
            port: {key: value for key, value in output.items() if key != "columns"}
            for port, output in state["outputs"].items()
        }
    return summary


def root_failures(states: Record, node: str, known: dict[str, list[str]]) -> list[str]:
    """Return the nodes whose own errors blocked a node, resolving each node of the run once."""
    pending = [(node, False)]
    while pending:
        key, expanded = pending.pop()
        state = states.get(key, {})
        sources = state.get("blocked_by") or []
        if expanded:
            known[key] = list(dict.fromkeys(root for source in sources for root in known[source]))
        elif key not in known:
            # A node that failed or was refused is its own cause; a node that did not run has none.
            known[key] = [key] if state.get("error") and not sources else []
            if sources:
                pending.append((key, True))
                pending.extend((source, False) for source in sources if source not in known)
    return known[node]


@dataclass
class Computation:
    """A column statistics computation in progress, which a request can cancel."""

    done: threading.Event = field(default_factory=threading.Event)
    cursor: SQLCursor | None = None
    canceled: bool = False
    error: str | None = None


def schema_changes(before: list[Record], after: list[Record], run: str) -> Record:
    """Columns added, removed or retyped since the previous successful run of the node."""
    old = {c["name"]: c["type"] for c in before}
    new = {c["name"]: c["type"] for c in after}
    return {
        "previous_run": run,
        "added": [name for name in new if name not in old],
        "removed": [name for name in old if name not in new],
        "retyped": [
            {"name": name, "before": old[name], "after": new[name]}
            for name in new
            if name in old and old[name] != new[name]
        ],
    }


def reads_only(sql: str, tables: set[str]) -> bool:
    """Whether a query reads only the given relations, besides its own common table expressions."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return False
    if not isinstance(tree, (exp.Query, exp.Pivot)):
        return False
    local = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier) or table.args.get("db") or table.args.get("catalog"):
            return False
        if table.name not in tables | local:
            return False
    return True


def column_statistics(cursor: SQLCursor, dataset: Dataset) -> dict[str, Record]:
    """Nulls, distinct values, range, distribution or top values of each column of a whole result."""
    view = qi(dataset.table)
    summary = [
        # The null percentage is a DECIMAL, which the isolated SQL worker returns as text.
        (*row[:-1], float(row[-1]) if row[-1] is not None else None)
        for row in cursor.execute(f"SUMMARIZE SELECT * FROM {view}").fetchall()
    ]
    # Only an exact count can tell a key from a column with a few duplicates.
    candidates = [
        (index, name)
        for index, (name, _, _, _, distinct, *_, count, nulls) in enumerate(summary)
        if count and not nulls and distinct >= UNIQUE_ESTIMATE * count
    ]
    exact = {}
    if candidates:
        counts = cursor.execute(
            "SELECT " + ", ".join(f"count(DISTINCT {qi(name)})" for _, name in candidates) + f" FROM {view}"
        ).fetchone()
        assert counts is not None
        exact = {index: value for (index, _), value in zip(candidates, counts, strict=True)}
    result: dict[str, Record] = {}
    histograms, bindings, tops = [], {}, []
    for index, (name, type_name, low, high, distinct, *_, count, nulls) in enumerate(summary):
        distinct = exact.get(index, distinct)
        entry: Record = {
            "type": type_name,
            "nulls": nulls,
            "distinct": distinct,
            "count": count,
        }
        numeric, temporal = NUMERIC_TYPES.fullmatch(type_name), TEMPORAL_TYPES.fullmatch(type_name)
        if (numeric or temporal) and low is not None:
            entry.update(min=low, max=high)
            # NaN and infinite numbers or dates cannot bound histogram bins.
            if low != high and not {low.lstrip("-"), high.lstrip("-")} & {"nan", "inf", "infinity"}:
                cast = "DOUBLE" if numeric else "TIMESTAMP"
                bindings[f"low_{index}"], bindings[f"high_{index}"] = low, high
                histograms.append(
                    (
                        name,
                        f"map_values(histogram(CAST({qi(name)} AS {cast}), equi_width_bins("
                        f"CAST($low_{index} AS {cast}), CAST($high_{index} AS {cast}), {HISTOGRAM_BINS}, true)))",
                    )
                )
        elif not NESTED_TYPE.fullmatch(type_name) and count and distinct < count:
            tops.append(
                f"(SELECT {index} AS position, CAST({qi(name)} AS VARCHAR) AS value, count(*) AS frequency "
                f"FROM {view} WHERE {qi(name)} IS NOT NULL GROUP BY ALL ORDER BY frequency DESC, value LIMIT {TOP_VALUES})"
            )
        entry["unique"] = bool(count) and distinct >= count and not nulls
        result[name] = entry
    if histograms:
        row = cursor.execute(
            "SELECT " + ", ".join(expression for _, expression in histograms) + f" FROM {view}", bindings
        ).fetchone()
        assert row is not None
        for (name, _), counts in zip(histograms, row, strict=True):
            result[name]["histogram"] = counts
    if tops:
        names = [row[0] for row in summary]
        for position, value, frequency in cursor.execute(" UNION ALL ".join(tops)).fetchall():
            result[names[position]].setdefault("top", []).append({"value": value, "rows": frequency})
    return result


class Results:
    def __init__(
        self,
        store: Store,
        projects: Projects,
        catalog: Catalog,
        pool: ContextPool,
        lock: threading.RLock,
        active: dict[str, RunToken],
    ) -> None:
        self.store, self.projects, self.catalog, self.pool = store, projects, catalog, pool
        # The engine lock and the active runs it guards.
        self.lock, self.active = lock, active
        # Column statistics being computed, by result generation.
        self.partitions: PartitionResults | None = None
        self.computations: dict[str, Computation] = {}
        # Rows matching recent sample filters and searches, by result generation, so that
        # paging, sorting or drawing another sample does not count them again.
        self.counts: OrderedDict[tuple[str, str, str], int] = OrderedDict()

    def statuses(self, worktree: str, environment: str) -> Record:
        self.projects.get(worktree)
        self.catalog.environment(environment)
        context = self.pool.find(worktree, environment)
        if context is None:
            with self.lock:
                active = self.active.get(worktree)
            return {
                "nodes": {},
                "active": active_run(self.store.get("run", active["id"])) if active else None,
            }
        with context.lock:
            result: dict[str, Record] = {
                node: {
                    "outputs": {port: dataset.public() for port, dataset in outputs.items()},
                    "error": context.errors.get(node),
                    "execution_status": context.node_status.get(node),
                }
                for node, outputs in context.outputs.items()
            }
            for node, status in context.node_status.items():
                result.setdefault(
                    node, {"outputs": {}, "error": context.errors.get(node), "execution_status": status}
                )
            for node, error in context.errors.items():
                result.setdefault(
                    node, {"outputs": {}, "error": error, "execution_status": context.node_status.get(node)}
                )
                result[node]["error_run"] = context.result_runs.get(node)
            generations = {
                node: next(iter(context.outputs.get(node, {}).values())).run
                if context.outputs.get(node)
                else run
                for node, run in context.result_runs.items()
            }
        error_runs = {node: run for node, value in result.items() if (run := value.get("error_run"))}
        # A run that retention already expired explains nothing.
        runs = {
            run: record
            for run in set(generations.values()) | set(error_runs.values())
            if (record := self.store.get("run", run))
        }
        error_runs = {
            node: run for node, run in error_runs.items() if node in runs.get(run, {}).get("nodes", {})
        }
        generations = {
            node: run for node, run in generations.items() if node in runs.get(run, {}).get("nodes", {})
        }
        # Blocked nodes name the failures behind them in their own run, so that a later run
        # of an ancestor leaves the explanation intact. Many nodes share each failure.
        causes: dict[str, Record] = {}
        resolved: defaultdict[str, dict[str, list[str]]] = defaultdict(dict)
        for node, run_id in error_runs.items():
            states = runs[run_id]["nodes"]
            result[node]["diagnostic"] = states[node].get("diagnostic")
            result[node]["error_detail"] = states[node].get("error_detail")
            if not states[node].get("blocked_by"):
                continue
            roots = root_failures(states, node, resolved[run_id])
            result[node]["error_causes"] = [f"{run_id}:{root}" for root in roots]
            for root in roots:
                causes.setdefault(
                    f"{run_id}:{root}",
                    {
                        "node": root,
                        "outputs": {},
                        **failure(states[root]["error"], states[root].get("error_detail")),
                        "execution_status": states[root]["status"],
                        "error_run": run_id,
                        "diagnostic": states[root].get("diagnostic"),
                    },
                )
        for node, run_id in generations.items():
            state = runs[run_id]["nodes"][node]
            result.setdefault(node, {"outputs": {}, "error": None, "execution_status": state["status"]})
            result[node]["results"] = state.get("results", [])
            result[node]["result_run"] = run_id
        with self.lock:
            active = self.active.get(worktree)
        return {
            "nodes": result,
            "causes": causes,
            "active": active_run(self.store.get("run", active["id"])) if active else None,
        }

    def generation_valid(self, worktree: str, environment: str, dataset_id: str) -> bool:
        """Whether a result generation is still current, so a lineage view may keep using it."""
        context = self.pool.get(worktree, environment)
        with context.lock:
            dataset = context.datasets.get(dataset_id)
            return bool(
                dataset and (dataset.status == "valid" or dataset.historical or dataset.opaque_python)
            )

    def find_dataset(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> tuple[Context, Dataset]:
        if self.partitions:
            loaded = self.partitions.load(worktree, environment, node, port, partition_context)
            if loaded:
                return loaded
        context = self.pool.get(worktree, environment)
        dataset = context.outputs.get(node, {}).get(port)
        if not dataset:
            snapshot = self.projects.snapshot(worktree)
            if snapshot["bundle"]:
                nodes, _, boundaries = expand(snapshot["bundle"], tolerant=True)
                if node not in nodes and node not in boundaries:
                    raise missing_node(nodes, node)
                outputs = output_ports(nodes, boundaries, node)
                if port not in outputs:
                    available = ", ".join(f"`{name}`" for name in outputs) or "none"
                    raise Problem(f"Output `{port}` not found on `{node}`; outputs: {available}", 404)
                producer, producer_port = outputs[port]
                dataset = context.outputs.get(producer, {}).get(producer_port)
        if not dataset:
            raise Problem("No materialized result. Run this node to preview its output.", 404)
        return context, dataset

    def _output_filter(
        self, worktree: str, environment: str, text: str, columns: list[str]
    ) -> tuple[str, Record, set[str]]:
        bundle = self.projects.snapshot(worktree)["bundle"] if VARIABLE_REFERENCE.search(text) else None
        return sample_condition(
            text,
            columns,
            bundle,
            environment,
            computed=self.pool.computed(worktree, environment, bundle) if bundle else None,
        )

    def aggregate(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str,
        group_by: list[str],
        measures: list[Measure],
        filter: str,
        order: list[list[str]],
        limit: int,
        offset: int,
    ) -> Record:
        context, dataset = self.find_dataset(worktree, environment, node, port)
        condition, bindings, used = self._output_filter(
            worktree, environment, filter, [c["name"] for c in dataset.columns]
        )
        query, fields = aggregate_query(dataset, group_by, measures, condition, order)
        page = max(1, min(limit, MAX_PREVIEW_ROWS))
        offset = max(0, offset)
        with reading(context, [dataset]) as cursor:
            try:
                rows = cursor.execute(f"{query} LIMIT {page + 1} OFFSET {offset}", bindings).fetchall()
            except duckdb.InterruptException:
                raise
            except duckdb.Error as error:
                raise Problem(f"Cannot aggregate this output: {error}", 422) from error
        used.update(group_by)
        used.update(m.column for m in measures if m.column is not None)
        return {
            "dataset": dataset.id,
            "status": dataset.status,
            "node": node,
            "port": port,
            "offset": offset,
            "next_offset": offset + page if len(rows) > page else None,
            "rows": [dict(zip(fields, clean(row), strict=True)) for row in rows[:page]],
            "source_columns": {c["name"]: {"type": c["type"]} for c in dataset.columns if c["name"] in used},
        }

    def preview(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        limit: int = 100,
        offset: int = 0,
        sample: Sample | None = None,
        partition_context: Record | None = None,
        only: list[str] | None = None,
    ) -> Record:
        """A page of a node output's sample: first or random rows, filtered and sorted.

        The sample only selects which retained rows are shown; it never changes the result.
        `only` names the columns to return, for a reader that draws a few columns of a wide
        output: the sample still filters, searches and sorts on every column.
        """
        context, dataset = self.find_dataset(worktree, environment, node, port, partition_context)
        columns = [c["name"] for c in dataset.columns]
        wanted = None if only is None else set(only)
        shown = dataset.columns if wanted is None else [c for c in dataset.columns if c["name"] in wanted]
        sample = sample or Sample()
        sample.order = sample_order(sample.order, columns)
        check_sample(sample.method, sample.rows, sample.seed)
        condition, bindings, _ = self._output_filter(worktree, environment, sample.filter, columns)
        bindings = sample_bindings(sample, bindings)
        page = max(1, min(limit, MAX_PREVIEW_ROWS))
        with reading(context, [dataset]) as cursor:
            try:
                rows, matched = self._sample_page(
                    cursor, dataset, sample, condition, bindings, shown, page, max(0, int(offset))
                )
            except duckdb.InterruptException:
                raise
            except duckdb.Error as error:
                raise Problem(f"Cannot read this sample: {error}", 422) from error
        run = self.store.get("run", dataset.run)
        with context.lock:
            error = context.errors.get(dataset.node)
            error_run = context.result_runs.get(dataset.node)
        state = (
            self.partitions.evidence(worktree, environment, dataset)
            if self.partitions and dataset.partition
            else run["nodes"][dataset.node]
        )
        if dataset.partition:
            error, detail = state.get("error"), state.get("error_detail")
        else:
            # The failure's code is in the run that failed, which can follow this result.
            failed = self.store.get("run", error_run) if error and error_run else None
            detail = (failed or {}).get("nodes", {}).get(dataset.node, {}).get("error_detail")
        return {
            **dataset.public(),
            "columns": shown,
            "rows": [{"id": row[0], "values": clean(row[1:])} for row in rows],
            # Rows to page through: the sample's rows, or every matching row without a size.
            "filtered_count": matched if sample.rows is None else min(matched, sample.rows),
            "matched_count": matched,
            "offset": offset,
            "results": state.get("results", []),
            "commit": run["commit"],
            "environment": environment,
            "error": error,
            "error_detail": detail,
        }

    def _sample_page(
        self,
        cursor: SQLCursor,
        dataset: Dataset,
        sample: Sample,
        condition: str,
        bindings: Record,
        shown: list[dict[str, str]],
        page: int,
        start: int,
    ) -> tuple[list[tuple[Any, ...]], int]:
        """A page of a sample and the number of rows matching its filter and search.

        Each read converts the searched values to text again, so the count comes from an earlier
        page of the same sample, from the last page, or from the page query itself.
        """
        key = (dataset.id, condition, json.dumps(bindings, sort_keys=True, default=str))
        with self.lock:
            matched = self.counts.get(key)
        types = column_types(cursor, dataset) if sample.search else None
        common, row, ordering = sample_query(dataset, sample, condition, types)
        names = [row, *(c["name"] for c in shown)]
        projection = ", ".join(qi(name) for name in names)
        window = f"ORDER BY {ordering} LIMIT {page} OFFSET {start}"
        if matched is None and sample.search and sample.rows is None and dataset.count <= SINGLE_PASS_ROWS:
            # The page counts its sample's rows while searching them once. It reads its whole rows
            # again from the retained result: a second reference to `base` would copy it.
            total = qi(row_alias([*(c["name"] for c in dataset.columns), row]))
            found = cursor.execute(
                common
                + f", page AS (SELECT {qi(row)}, count(*) OVER () AS {total} FROM chosen {window}) "
                + f"SELECT {projection}, {total} FROM page "
                + f"JOIN ({retained_rows(dataset, row)}) retained USING ({qi(row)}) ORDER BY {ordering}",
                bindings,
            ).fetchall()
            rows = [values[:-1] for values in found]
            matched = int(found[0][-1]) if found else None
        else:
            rows = cursor.execute(common + f"SELECT {projection} FROM chosen {window}", bindings).fetchall()
        if matched is None:
            # The last page of a sample smaller than its size holds the last matching row.
            last = len(rows) < page and (bool(rows) or start == 0)
            if last and (sample.rows is None or start + len(rows) < sample.rows):
                matched = start + len(rows)
            else:
                count = cursor.execute(common + "SELECT count(*) FROM matched", bindings).fetchone()
                assert count is not None
                matched = int(count[0])
        with self.lock:
            self.counts[key] = matched
            self.counts.move_to_end(key)
            while len(self.counts) > MAX_COUNTS:
                self.counts.popitem(last=False)
        return rows, matched

    def statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        """Column statistics of a result when they were computed, and its schema changes."""
        _, dataset = self.find_dataset(worktree, environment, node, port, partition_context)
        return self._statistics_response(worktree, environment, dataset)

    def compute_statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        """Compute the column statistics of a whole retained result, once per result generation.

        A concurrent request for the same result waits for the first one instead of scanning again.
        """
        context, dataset = self.find_dataset(worktree, environment, node, port, partition_context)
        if dataset.statistics is None:
            with self.lock:
                computation = self.computations.get(dataset.id)
                owner = computation is None
                if computation is None:
                    computation = self.computations[dataset.id] = Computation()
            if owner:
                self._compute_statistics(context, dataset, computation)
            else:
                computation.done.wait(READ_TIMEOUT + 5)
                if dataset.statistics is None:
                    raise Problem(computation.error or "Statistics are still being computed", 409)
        return self._statistics_response(worktree, environment, dataset)

    def cancel_statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        _, dataset = self.find_dataset(worktree, environment, node, port, partition_context)
        with self.lock:
            computation = self.computations.get(dataset.id)
            if computation is None:
                return {"canceled": False}
            computation.canceled = True
            cursor = computation.cursor
        if cursor is not None:
            interrupt(cursor)
        return {"canceled": True}

    def _compute_statistics(self, context: Context, dataset: Dataset, computation: Computation) -> None:
        started, computed = time.monotonic(), now()
        try:
            # A request that finished just before this one registered has already computed them.
            if dataset.statistics is not None:
                return
            with reading(context, [dataset]) as cursor:
                with self.lock:
                    computation.cursor = cursor
                    canceled = computation.canceled
                if canceled:
                    raise duckdb.InterruptException("Statistics computation canceled")
                try:
                    columns = column_statistics(cursor, dataset)
                except duckdb.InterruptException:
                    raise
                except duckdb.Error as error:
                    raise Problem(f"Cannot compute statistics: {error}", 422) from error
            dataset.statistics = {
                "computed": computed,
                "duration": time.monotonic() - started,
                "count": dataset.count,
                "columns": columns,
            }
        except duckdb.InterruptException as error:
            computation.error = (
                "Statistics computation canceled"
                if computation.canceled
                else "Statistics computation stopped"
            )
            raise Problem(computation.error, 409) from error
        except Problem as error:
            computation.error = str(error)
            raise
        finally:
            with self.lock:
                self.computations.pop(dataset.id, None)
            computation.done.set()

    def _statistics_response(self, worktree: str, environment: str, dataset: Dataset) -> Record:
        previous = self.store.previous_outputs(worktree, environment, dataset.node, dataset.run)
        before = (previous or {}).get("outputs", {}).get(dataset.port)
        return {
            "dataset": dataset.id,
            "status": dataset.status,
            "count": dataset.count,
            "columns": dataset.columns,
            "statistics": dataset.statistics,
            "schema": schema_changes(before["columns"], dataset.columns, previous["run"])
            if previous and before
            else None,
        }

    def test_rows(
        self,
        worktree: str,
        environment: str,
        node: str,
        test: str,
        limit: int = 100,
        offset: int = 0,
        partition_context: Record | None = None,
    ) -> Record:
        """The failing rows of a data test, recomputed on demand from the retained result.

        The query is the one the run recorded for the displayed result; it must read only
        that result's outputs and inputs. Rows are paged and never stored.
        """
        context = self.pool.get(worktree, environment)
        with context.lock:
            outputs = dict(context.outputs.get(node, {}))
        assert self.partitions is not None
        description = self.partitions.describe(worktree, environment)
        partitioned = description["nodes"].get(node, {}).get("partitioned")
        if partitioned:
            storage, _, entry = self.partitions.selected(worktree, environment, partition_context)
            if entry is None:
                raise Problem("Choose one key to inspect its failing rows", 422)
            artifacts = storage.result(node, entry["key_hash"]).get("success", {}).get("artifacts", {})
            outputs = {}
            for port in artifacts:
                loaded = self.partitions.load(worktree, environment, node, port, partition_context)
                if loaded:
                    context, outputs[port] = loaded
        if not outputs:
            raise Problem("No materialized result. Run this node to see its failing rows.", 404)
        datasets = list(outputs.values())
        if any(dataset.status != "valid" for dataset in datasets):
            raise Problem("This result is stale. Run the node again to see its failing rows.", 409)
        run = self.store.get("run", datasets[0].run)
        evidence = (
            self.partitions.evidence(worktree, environment, datasets[0])
            if partitioned
            else run["nodes"][node]
        )
        statement = next((s for s in evidence.get("statements", []) if s.get("test_name") == test), None)
        if statement is None:
            raise Problem("This test did not run for the displayed result", 404)
        if partitioned:
            with reading(context, datasets) as cursor, context.lock:
                replacements = PartitionLineage(self.partitions.engine).test_inputs(context, cursor, datasets)
            statement = {
                **statement,
                "sql": sql(rename_tables(sqlglot.parse_one(statement["sql"], read="duckdb"), replacements)),
            }
        readable = {dataset.id: dataset for dataset in datasets}
        with context.lock:
            for dataset in datasets:
                for dependency in dataset.dependencies.values():
                    source = context.datasets.get(dependency)
                    if source is None or source.status != "valid":
                        raise Problem("An input of this result was replaced. Run the node again.", 409)
                    readable[source.id] = source
        if not reads_only(statement["sql"], set(readable)):
            raise Problem("This test reads other resources; its failing rows cannot be recomputed", 422)
        bindings = statement.get("bindings") or {}
        query = f'SELECT * FROM ({statement["sql"]}) AS "_duckpad_test"'
        page = max(1, min(limit, MAX_PREVIEW_ROWS))
        with reading(context, readable.values()) as cursor:
            try:
                described = cursor.execute("DESCRIBE " + statement["sql"], bindings).fetchall()
                count_row = cursor.execute(f"SELECT count(*) FROM ({query})", bindings).fetchone()
                assert count_row is not None
                rows = cursor.execute(
                    f"{query} LIMIT {page} OFFSET {max(0, int(offset))}", bindings
                ).fetchall()
            except duckdb.InterruptException:
                raise
            except duckdb.Error as error:
                raise Problem(f"Cannot recompute the failing rows: {error}", 422) from error
        return {
            "test": test,
            "run": run["id"],
            "severity": statement.get("test_severity"),
            "output": statement.get("message_output"),
            "columns": [{"name": c[0], "type": c[1]} for c in described],
            "rows": [{"id": offset + index, "values": clean(row)} for index, row in enumerate(rows)],
            "filtered_count": count_row[0],
            "offset": offset,
        }

    def compile(
        self, worktree: str, environment: str, node_id: str, *, partition: Record | None = None
    ) -> list[Record]:
        """The statements of a node subtree, compiled from the current files without running them."""
        snapshot = self.projects.snapshot(worktree)
        self.catalog.environment(environment)
        if not snapshot["bundle"]:
            raise Problem("Project files are invalid", 422, snapshot["diagnostics"])
        nodes, edges, _ = expand_for(
            snapshot["bundle"],
            environment,
            tolerant=False,
            computed=self.pool.computed(worktree, environment, snapshot["bundle"]),
            partition=partition,
        )
        selected = [key for key in nodes if in_subtree(key, node_id)]
        if not selected:
            raise missing_node(nodes, node_id)
        output = []
        for key in selected:
            node = nodes[key]
            if node.get("error"):
                raise Problem(node["error"], 422)
            if node.get("language") == "python":
                raise Problem(
                    "Python has no compiled SQL; inspect its code and the opaque lineage boundary", 422
                )
            captured, secrets = self.pool.connections.capture(
                worktree, connection_references(node), environment
            )
            inputs = {
                e["target_handle"]: qi("input_" + e["source"].replace("::", "_") + "_" + e["source_handle"])
                for e in edges
                if e["target"] == key
            }
            for port in node["parsed"]["inputs"]:
                if port not in inputs:
                    raise Problem(f"Connect input {port} before compiling")
            input_schemas = {}
            context = self.pool.find(worktree, environment)
            if context:
                with context.lock:
                    for edge in edges:
                        if edge["target"] == key:
                            dataset = context.outputs.get(edge["source"], {}).get(edge["source_handle"])
                            if dataset:
                                input_schemas[edge["target_handle"]] = dataset.columns
            statements = compile_node(
                node,
                inputs,
                {p: "output_" + p for p in node["parsed"]["outputs"]},
                captured,
                self.store.paths.project_files(snapshot["worktree"]["project"], worktree, environment),
                input_schemas,
            )
            filter_statements(statements, node, partition)
            for statement in statements:
                # Source substitution values are private execution metadata.
                statement.pop("source_location", None)
                statement["sql"] = redact(statement["sql"], secrets)
            if partition and partition.get("plan"):
                for statement in statements:
                    statement["partition_plan"] = True
            output.extend(variables.annotate(statements, node))
        return output
