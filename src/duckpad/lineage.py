"""On-demand relational witnesses over immutable, materialized execution data.

DuckDB executes value queries unchanged. Explanations are separate SQL queries:
they never reopen a source resource or change result values or cardinalities.
"""

import json
import logging
import threading
from contextlib import contextmanager
from typing import NamedTuple

from sqlglot import exp
from sqlglot.errors import SqlglotError

from .execution.contexts import abandon_reader
from .execution.samples import column_types, lineage_request, search_condition
from .partition_lineage import PartitionLineage
from .projection import lineage_source
from .sql_groups import parse_query
from .sql_operations import aggregate_operation
from .sqlast import explained, sql
from .trace import Coverage, TraceQuery
from .trace.coverage import INTERNAL_ERROR, OutsideCellLineage, limitation
from .trace.describe import Display
from .trace.step import Cells
from .util import Problem, clean, qi, uid

PAGE_SIZE = 5
INTERRUPTED = "Lineage interrupted by recalculation. Select a cell in the new result."
# Up to this many rows, a page reads the first records of each branch instead of sorting every cell.
BRANCH_ROWS = 100_000


def selected_operand(tracer, operand):
    part = next((part for key, _, part in tracer.operands if key == operand), None)
    if part is None:
        raise Problem("Unknown calculation operand", 422)
    return part


def union(queries):
    return " UNION ALL ".join(queries)


def record(row):
    """A contribution record, in the column order `TraceQuery.contribution` projects."""
    return {
        "dataset": row[0],
        "node": row[1],
        "port": row[2],
        "row": row[3],
        "column": row[4],
        "value": clean(json.loads(row[5], parse_constant=str)) if row[5] is not None else None,
        "source": row[6],
    }


def page_statements(cells, offset, page_size):
    """The statements reading a page of records, plus one row telling whether more follow,
    and counting every record."""
    offset, page_size = int(offset), int(page_size)
    branches = [sql(branch.query) for branch in cells.branches]
    records = union(branches)
    # A cell is identified by these columns: the other columns of its record depend on them.
    # A branch holds one column of one relation, so its own records are ordered by row alone.
    cell = "dataset, row_id, column_name"
    order = "row_id" if len(branches) == 1 else cell
    distinct = "" if cells.exact else "DISTINCT "
    rows = f"LIMIT {page_size + 1} OFFSET {offset}"
    reach = offset + page_size + 1
    if cells.order:
        keys, ordering = [], []
        for i, item in enumerate(cells.order.expressions):
            key = f"_dp_order_{i}"
            keys.append(item.this.as_(key))
            projected = item.copy()
            projected.set("this", exp.column(key))
            ordering.append(sql(projected))
        sort = ", ".join([*ordering, cell])
        parts = []
        for branch in cells.branches:
            query = branch.query.select(*keys)
            deduplicate = (
                "" if cells.exact else f"QUALIFY row_number() OVER (PARTITION BY {cell} ORDER BY {sort})=1"
            )
            parts.append(f"(SELECT * FROM ({sql(query)}) b {deduplicate} ORDER BY {sort} LIMIT {reach})")
        fields = "dataset, node, port, row_id, column_name, value, source"
        deduplicate = (
            "" if cells.exact else f"QUALIFY row_number() OVER (PARTITION BY {cell} ORDER BY {sort})=1"
        )
        page = f"SELECT {fields} FROM ({union(parts)}) contributions {deduplicate} ORDER BY {sort} {rows}"
    elif cells.exact and reach <= BRANCH_ROWS:
        # The first rows of the page order are among the first rows of each branch.
        first = union(
            f"(SELECT * FROM ({branch}) branch ORDER BY row_id LIMIT {reach})" for branch in branches
        )
        page = f"SELECT * FROM ({first}) contributions ORDER BY {order} {rows}"
    else:
        # Only cell identities are deduplicated and sorted; values are formatted for the page alone.
        identities = f"SELECT {distinct}{order} FROM ({records}) cells ORDER BY {order} {rows}"
        page = (
            f"SELECT {distinct}* FROM ({records}) contributions "
            f"WHERE ({order}) IN ({identities}) ORDER BY {order}"
        )
    counted = records if cells.exact else f"SELECT DISTINCT {cell} FROM ({records}) cells"
    return page, f"SELECT COUNT(*) FROM ({counted}) counted"


def first_of_each(contributions, limit):
    """The first record of each column in a complete page, as `Lineage.first_inputs` reads them."""
    found = {}
    for item in contributions:
        found.setdefault((item["dataset"], item["column"]), dict(item))
    return list(found.values())[:limit]


def aggregate_value_bound(dataset, index):
    dtype = dataset.columns[index]["type"]
    bound = 256 if dtype.endswith("[]") else 4096 if dtype == "VARCHAR" else None
    if not bound or not dataset.query or lineage_source(dataset):
        return None
    try:
        tree = parse_query(dataset.query)
    except SqlglotError:
        return None
    if (
        isinstance(tree, exp.Select)
        and len(tree.expressions) == len(dataset.columns)
        and tree.expressions[index].find(exp.ArrayAgg, exp.GroupConcat)
    ):
        return bound
    return None


def incomplete(response, warning, category=Coverage.category):
    """An explanation that states its limitation instead of presenting partial results as complete."""
    response.update(
        **limitation(category),
        complete=False,
        warnings=[warning],
        contributions=[],
        total=0,
        context=[],
        context_total=0,
    )
    return response


class Traced(NamedTuple):
    """The contribution cells of a traced value, and of the distinct value chosen with `group`."""

    contributions: Cells
    selection: Cells
    distinct: tuple[str, str] | None
    chosen: Cells
    grouped: bool


class Lineage:
    def __init__(self, engine):
        self.engine = engine
        self.partitions = PartitionLineage(engine)

    @contextmanager
    def reading(self, worktree, environment, dataset_id, column, partition_context, canceled):
        """Open an explained result with every result it reads, as `(context, dataset, cursor, replaced)`.

        `replaced()` tells whether a recalculation stopped the reading or replaced the
        explained result. Setting `canceled`, as `abandon` does, stops the reading.
        """
        context = self.engine.context(worktree, environment)
        dataset = context.datasets.get(dataset_id)
        if not dataset or (dataset.status != "valid" and not (dataset.historical or dataset.opaque_python)):
            raise Problem(
                "This result generation is unavailable or stale. Recompute and select a new cell.", 409
            )
        if column not in [c["name"] for c in dataset.columns]:
            raise Problem("Unknown column", 404)
        if dataset.partition or dataset.partition_context:
            _, manifest, entry = self.engine.partitions.selected(worktree, environment, partition_context)
            if dataset.partition and (not entry or entry["key_hash"] != dataset.partition["key_hash"]):
                raise Problem("Partition context does not match this result generation", 409)
            if dataset.partition_context and manifest["id"] != dataset.partition_context["manifest"]:
                raise Problem("Partition manifest does not match this result generation", 409)
        elif partition_context:
            self.engine.partitions.selected(worktree, environment, partition_context)
        self.engine.partitions.authorize(worktree, dataset.node)
        visited = {}

        def visit(data):
            if data.id in visited:
                return
            visited[data.id] = data
            if data.status != "valid" and not (data.historical or data.opaque_python):
                raise Problem("A lineage dependency is stale", 409)
            if data.origins:
                return
            for dependency in data.dependencies.values():
                if dependency not in context.datasets:
                    if data.partition:
                        continue
                    raise Problem("A lineage dependency was replaced", 409)
                visit(context.datasets[dependency])

        def readable(cursor):
            """Every result the explanation reads, once retained partition inputs are restored."""
            self.partitions.restore_inputs(context, cursor, dataset)
            visit(dataset)
            return visited.values()

        canceled = canceled or threading.Event()

        def replaced():
            return (
                canceled.is_set()
                or (dataset.status != "valid" and not (dataset.historical or dataset.opaque_python))
                or context.datasets.get(dataset_id) is not dataset
            )

        with lineage_request(context, readable, canceled) as cursor:
            yield context, dataset, cursor, replaced

    def explain(
        self,
        worktree,
        environment,
        dataset_id,
        row,
        column,
        offset=0,
        group=None,
        context_values=False,
        *,
        page_size=PAGE_SIZE,
        partition_context=None,
        operand=None,
        canceled=None,
    ):
        """Explain one cell: a `CellExplanation` (lineage_models). `canceled` stops the explanation."""
        page_size = max(1, min(100, page_size))
        with self.reading(worktree, environment, dataset_id, column, partition_context, canceled) as (
            context,
            dataset,
            cursor,
            replaced,
        ):
            evidence = self.engine.store.get("run", dataset.run) or {}
            state = evidence.get("nodes", {}).get(dataset.node, {})
            names = set(state.get("variables", {}).values())
            names.update(name for refs in state.get("references", {}).values() for name in refs)
            resolved = {name: value for name, value in evidence.get("variables", {}).items() if name in names}
            response = {
                "variables": resolved,
                "environment": environment,
                "request": uid("lineage_"),
                "dataset": dataset_id,
                "execution": dataset.run,
                "commit": evidence.get("commit"),
                "node": dataset.node,
                "port": dataset.port,
                "row": row,
                "column": column,
                # Unknown until the step is identified: an incomplete explanation can stop before.
                "kind": None,
                "complete": True,
                "warnings": [],
                "offset": offset,
                "page_size": page_size,
            }
            try:
                response["value"], length = self.value(cursor, dataset, row, column)
                if length is not None:
                    response["value_length"] = length
                response["sql"] = dataset.query
                response["partition_context"] = partition_context
                origin = self.partitions.origin_response(context, cursor, dataset, row, column, response)
                if origin is not None:
                    return origin
                if dataset.opaque_python:
                    return self.python(context, cursor, dataset, response)
                if lineage_source(dataset):
                    response.update(
                        kind="source",
                        expression=column,
                        total=1,
                        contributions=[
                            {
                                "dataset": dataset.id,
                                "node": dataset.node,
                                "port": dataset.port,
                                "row": row,
                                "column": column,
                                "value": response["value"],
                                "source": True,
                            }
                        ],
                        context_total=0,
                        context=[],
                    )
                else:
                    self.trace(context, cursor, dataset, response, group, context_values, operand)
                self.partitions.annotate(context, response)
                if replaced():
                    raise Problem(INTERRUPTED, 409)
                return response
            except Coverage as error:
                if replaced():
                    raise Problem(INTERRUPTED, 409) from error
                return incomplete(response, str(error), error.category)
            except Exception as error:
                if replaced():
                    raise Problem(INTERRUPTED, 409) from error
                if isinstance(error, Problem):
                    raise
                logging.getLogger(__name__).warning("Cell lineage replay failed", exc_info=True)
                warning = "Duckpad could not explain this value. The server log has the details."
                return incomplete(response, warning, INTERNAL_ERROR)

    def contributing_rows(
        self,
        worktree,
        environment,
        dataset_id,
        row,
        column,
        input_dataset,
        offset=0,
        group=None,
        context_values=False,
        *,
        page_size=PAGE_SIZE,
        partition_context=None,
        operand=None,
        search="",
        canceled=None,
    ):
        """Page the whole rows of one input that contribute to a cell: `ContributingRows` (lineage_models)."""
        page_size = max(1, min(100, page_size))
        with self.reading(worktree, environment, dataset_id, column, partition_context, canceled) as (
            context,
            dataset,
            cursor,
            replaced,
        ):
            try:
                value, _ = self.value(cursor, dataset, row, column)
                # Sources, Python steps and retained partition origins have no contributing rows.
                origin = self.partitions.origin_response(
                    context, cursor, dataset, row, column, {"variables": {}, "value": value}
                )
                if origin is not None or dataset.opaque_python or lineage_source(dataset):
                    raise Problem("This value has no contributing rows to open", 422)
                tracer = TraceQuery(context, cursor, dataset, row)
                traced = self.traced(tracer, column, group, context_values, operand)
                data = next((d for d in tracer.sources.values() if d.id == input_dataset), None)
                if data is None or not traced.chosen:
                    raise Problem("This dataset does not contribute to the selected value", 422)
                page = self.rows(cursor, data, traced.chosen, offset, page_size, search)
                if replaced():
                    raise Problem(INTERRUPTED, 409)
                return page
            except Coverage as error:
                if replaced():
                    raise Problem(INTERRUPTED, 409) from error
                raise Problem(str(error), 422) from error
            except Exception as error:
                if replaced():
                    raise Problem(INTERRUPTED, 409) from error
                if isinstance(error, Problem):
                    raise
                logging.getLogger(__name__).warning("Contributing rows replay failed", exc_info=True)
                raise Problem(
                    "Duckpad could not explain this value. The server log has the details.", 422
                ) from error

    @staticmethod
    def value(cursor, dataset, row, column):
        """The explained value, and the full length of a list or text value read by its prefix."""
        stored = qi(dataset.stored(column))
        # Keep large aggregate values inside DuckDB. The panel displays a prefix;
        # exact comparisons and replay still read the complete typed cell in SQL.
        bound = aggregate_value_bound(dataset, [c["name"] for c in dataset.columns].index(column))
        projection = f"{stored}[1:{bound}], length({stored})" if bound else stored
        record = cursor.execute(
            f"SELECT {projection} FROM {qi(dataset.relation)} WHERE rowid=?", [row]
        ).fetchone()
        if record is None:
            raise Problem("Row not found", 404)
        length = record[1] if len(record) == 2 and record[1] and record[1] > bound else None
        return clean(record[0]), length

    @staticmethod
    def python(context, cursor, dataset, response):
        """An opaque Python step: pages of its captured parent results, where SQL lineage resumes."""
        parents = []
        for identity in dataset.dependencies.values():
            parent = context.datasets[identity]
            projection = ", ".join(qi(parent.stored(c["name"])) for c in parent.columns)
            rows = cursor.execute(
                f"SELECT rowid, {projection} FROM {qi(parent.relation)} ORDER BY rowid LIMIT ? OFFSET ?",
                [response["page_size"], response["offset"]],
            ).fetchall()
            parents.append(
                {
                    "dataset": parent.id,
                    "node": parent.node,
                    "port": parent.port,
                    "run": parent.run,
                    "count": parent.count,
                    "columns": parent.columns,
                    "rows": [{"row": record[0], "values": clean(record[1:])} for record in rows],
                }
            )
        response.update(
            **limitation(OutsideCellLineage.category),
            kind="python",
            expression="Opaque Python operation",
            complete=False,
            warnings=[
                "Python does not provide an input-cell mapping. Select a cell from the captured parent results to resume SQL lineage."
            ],
            parents=parents,
            total=0,
            contributions=[],
            context_total=0,
            context=[],
        )
        return response

    @staticmethod
    def traced(tracer, column, group, context_values, operand):
        """Trace a SQL cell's value; a COUNT(DISTINCT ...) value also traces its chosen distinct value."""
        tree = tracer.normalize(tracer.dataset)
        index = [c["name"] for c in tracer.dataset.columns].index(column)
        trace = tracer.trace(tree, index, context_values, operand=operand)
        if operand is not None:
            trace = selected_operand(tracer, operand)
        contributions, selection, distinct = trace
        # COUNT(DISTINCT ...) pages its distinct values, then the rows of a chosen one.
        grouped = bool(distinct) and not context_values
        chosen = contributions
        if grouped and group is not None:
            trace = tracer.trace(tree, index, False, group, operand)
            if operand is not None:
                trace = selected_operand(tracer, operand)
            chosen, selection, _ = trace
        return Traced(contributions, selection, distinct, chosen, grouped)

    def trace(self, context, cursor, dataset, response, group, context_values, operand):
        """Explain a cell computed by SQL: its contributions, the cells selecting its row, its calculation."""
        offset, page_size = response["offset"], response["page_size"]
        tracer = TraceQuery(context, cursor, dataset, response["row"])
        traced = self.traced(tracer, response["column"], group, context_values, operand)
        contributions, chosen, grouped = traced.contributions, traced.chosen, traced.grouped
        response["expression"] = tracer.expression
        response["kind"] = tracer.kind
        # Operand pages only need their own contributions.
        summary = not context_values and operand is None
        if summary:
            response["input_order"] = [
                {
                    "dataset": tracer.sources[c.table].id,
                    "column": tracer.original_column(tracer.sources[c.table], c.name),
                }
                for c in tracer.referenced(tracer.step.columns if tracer.step else [])
            ]
        if not grouped:
            page = self.page(cursor, chosen, offset, page_size)
        elif group is None:
            page = self.distinct_groups(cursor, traced.distinct, offset, page_size)
        else:
            page = self.page(cursor, chosen, offset, page_size)
            page["group"] = clean(json.loads(group, parse_constant=str))
        if contributions and summary:
            columns_read = max(1, sum(len(d.columns) for d in tracer.sources.values()))
            if (
                not grouped
                and not offset
                and (len(contributions.branches) == 1 or page["total"] == len(page["contributions"]))
            ):
                response["first_inputs"] = first_of_each(page["contributions"], columns_read)
            else:
                response["first_inputs"] = self.first_inputs(cursor, contributions, columns_read)
        response.update(page)
        selected = self.page(cursor, traced.selection, 0, page_size)
        response.update(
            context_total=selected["total"],
            context=selected["contributions"],
            tables=[
                {"dataset": data.id, "node": data.node, "port": data.port, "columns": data.columns}
                for data in tracer.sources.values()
            ],
        )
        if summary:
            response["calculation"] = tracer.describe(response)
            if tracer.operands and tracer.step is not None:
                display = Display(tracer, tracer.step.tree)
                response["operands"] = [
                    {
                        "id": key,
                        "formula": explained(display(expression)),
                        "value": clean(tracer.operand_values[key]),
                        "aggregate": expression.find(exp.AggFunc, exp.Window) is not None,
                        "operation": aggregate_operation(expression) or "expression",
                        **(
                            self.distinct_groups(cursor, part.distinct, 0, PAGE_SIZE)
                            if part.distinct
                            else self.page(cursor, part.contributions, 0, PAGE_SIZE)
                        ),
                    }
                    for key, expression, part in tracer.operands
                ]
        response["partition_groups"] = self.partitions.groups(context, cursor, chosen, tracer.sources)

    def abandon(self, worktree, environment, canceled):
        """Stop the explanation started with this event: its statement, then every later one."""
        canceled.set()
        context = self.engine.pool.find(worktree, environment)
        if context is not None:
            abandon_reader(context, canceled)

    @staticmethod
    def distinct_groups(cursor, distinct, offset, page_size):
        """A page of the distinct values a COUNT(DISTINCT ...) counts, instead of its contributions."""
        base, value_expression = distinct
        groups_query = f"SELECT to_json(v) AS value, COUNT(*) AS rows FROM (SELECT {value_expression} AS v {base}) q WHERE v IS NOT NULL GROUP BY v"
        total = cursor.execute(f"SELECT count(*) FROM ({groups_query})").fetchone()[0]
        rows = cursor.execute(
            groups_query + f" ORDER BY value LIMIT {page_size} OFFSET ?", [offset]
        ).fetchall()
        return {
            "group_total": total,
            "groups": [
                {"value": clean(json.loads(v, parse_constant=str)), "rows": count, "key": v}
                for v, count in rows
            ],
            # The contributions of one distinct value are read once it is chosen.
            "total": 0,
            "contributions": [],
        }

    @staticmethod
    def rows(cursor, dataset, cells, offset, page_size, search):
        """Page whole contributing rows, recomputed from witnesses and never stored."""
        projection = ", ".join(qi(dataset.stored(c["name"])) for c in dataset.columns)
        branches = [branch for branch in cells.branches if branch.dataset == dataset.id]
        count = total = 0
        records = []
        if branches:
            identities = union(f"SELECT row_id FROM ({sql(branch.query)}) branch" for branch in branches)
            if len(branches) > 1 or not branches[0].once:
                identities = f"SELECT DISTINCT row_id FROM ({identities}) cells"
            count = total = cursor.execute(f"SELECT count(*) FROM ({identities}) counted").fetchone()[0]
            parameters = {}
            if search:
                types = column_types(cursor, dataset)
                matching = search_condition(
                    [(qi(dataset.stored(c["name"])), types.get(c["name"], "")) for c in dataset.columns],
                    search,
                    "$search",
                )
                identities = (
                    f"SELECT rowid AS row_id FROM {qi(dataset.relation)} "
                    f"WHERE rowid IN ({identities}) AND {matching}"
                )
                parameters = {"search": search}
                filtered = f"SELECT count(*) FROM ({identities}) counted"
                total = cursor.execute(filtered, parameters).fetchone()[0]
            # Only identities are sorted to find the page; whole rows are read for that page alone.
            records = cursor.execute(
                f"SELECT rowid, {projection} FROM {qi(dataset.relation)} WHERE rowid IN "
                f"(SELECT row_id FROM ({identities}) selected ORDER BY row_id "
                f"LIMIT {int(page_size)} OFFSET {max(0, int(offset))}) ORDER BY rowid",
                parameters,
            ).fetchall()
        return {
            "dataset": dataset.id,
            "node": dataset.node,
            "port": dataset.port,
            "columns": dataset.columns,
            "count": count,
            "filtered_count": total,
            "rows": [{"id": row[0], "values": clean(row[1:])} for row in records],
        }

    @staticmethod
    def first_inputs(cursor, cells, limit):
        """The first record of each contributing column, from the first record of each branch."""
        firsts = union(
            f"(SELECT * FROM ({sql(branch.query)}) branch ORDER BY row_id LIMIT 1)"
            for branch in cells.branches
        )
        rows = cursor.execute(
            f"SELECT * FROM ({firsts}) firsts "
            "QUALIFY row_number() OVER (PARTITION BY dataset, column_name ORDER BY row_id)=1 "
            f"ORDER BY dataset, row_id, column_name LIMIT {limit}"
        ).fetchall()
        return [record(row) for row in rows]

    @staticmethod
    def page(cursor, cells, offset, page_size=PAGE_SIZE):
        """One page of contribution records, each cell once, and their total."""
        if not cells:
            return {"total": 0, "contributions": []}
        offset = max(0, offset)
        page, count = page_statements(cells, offset, page_size)
        rows = cursor.execute(page).fetchall()
        if len(rows) > page_size or (offset and not rows):
            total = cursor.execute(count).fetchone()[0]
        else:
            # The page ends with the last record: counting them all again is not needed.
            total = offset + len(rows)
        return {"total": total, "contributions": [record(row) for row in rows[:page_size]]}
