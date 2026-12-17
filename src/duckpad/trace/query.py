"""The explained cell, the relations it reads, and the dispatch to construct visitors."""

import contextlib

import duckdb
from sqlglot import exp

from ..datasets import Dataset
from ..element_positions import element_refs, positioned
from ..materialize import drop_relations, plan_materialization, publish_view, to_physical
from ..projection import dataset_projection, expanding, lineage_source
from ..reshape import dedup_window, reshape_input
from ..reshape_columns import UnsupportedReshape
from ..sql_subqueries import constant_recursion
from ..sqlast import explained, sql, volatile_call
from ..util import digest, qi
from . import builders as b
from .aggregate import AggregateVisitor
from .coverage import Coverage
from .describe import describe
from .nested import nested_proof
from .normalize import normalize
from .operands import trace_parts, values
from .reshape import deduplicate, reshape, witness_row
from .rows import DistinctVisitor, FilterVisitor, JoinVisitor, ProjectionVisitor
from .set_operation import SetOperationVisitor
from .step import Branch, Cells, Step, Trace
from .window import WindowVisitor, qualify_context

# The first visitor accepting a SELECT traces it.
VISITORS = (WindowVisitor, AggregateVisitor, DistinctVisitor, JoinVisitor, FilterVisitor, ProjectionVisitor)

# The explained row, joined as a relation to the candidate rows its witnesses identify.
RECORDED = "_dp_recorded"
# Up to this many compared columns, each recorded value is a scalar subquery (see `pinned`).
SCALAR_MATCHES = 16


class TraceQuery:
    def __init__(self, context, cursor, dataset, row, record=None):
        self.context, self.cursor, self.dataset = context, cursor, dataset
        self.row = row
        self.sources = {}
        self.grouped_keys = {}
        self.expression, self.kind = "", "projection"
        self.calculation = {}
        self.step = None
        self.operands = []
        self.operand_values = {}
        # Stored values read so far: results are immutable while they are explained.
        self.values = {}
        if record is not None:
            self.values.update(
                ((dataset.relation, dataset.stored(c["name"]), row), v)
                for c, v in zip(dataset.columns, record, strict=True)
            )
        # The explained row's witnesses and group values, read together.
        self.captured = [w["column"] for w in dataset.witnesses.values()] + list(dataset.groups.values())
        self.captured.extend(w["position"] for w in dataset.witnesses.values() if w.get("position"))

    def normalize(self, dataset):
        return normalize(self, dataset)

    def trace(self, tree, column_index, all_context=False, distinct_key=..., operand=None):
        """Contribution and selection cells of one output column, and its distinct value groups."""
        self.calculation = {}
        if not self.dataset.dependencies and constant_recursion(tree):
            self.expression = explained(tree)
            return Trace(Cells(), Cells())
        if any(w.get("nested") for w in self.dataset.witnesses.values()):
            return nested_proof(tree, self.dataset, self.sources).origin(self, column_index, all_context)
        if isinstance(tree, exp.SetOperation):
            return SetOperationVisitor(self).visit(tree, column_index, all_context)
        if shape := reshape_input(tree):
            return reshape(self, shape, column_index, all_context)
        if expanding(tree):
            return self.projection(tree, column_index, all_context)
        winner = dedup_window(tree)
        if winner is not None:
            return deduplicate(self, tree, winner, column_index, all_context)
        self.step = Step.analyze(self, tree, column_index, all_context, distinct_key)
        self.expression = explained(self.step.target)
        selection = qualify_context(self, self.step) if tree.args.get("qualify") else Cells()
        self.operands, self.operand_values = self.split(self.step, operand)
        if self.operands:
            self.kind = "expression"
            result = Trace.combine([part for _, _, part in self.operands])
            if not self.operand_values:
                # The union remains exact when DISTINCT collapses different operand
                # values into the same result. Only the displayed equation needs them.
                self.operands = []
        else:
            visitor = next(visitor for visitor in VISITORS if visitor.accepts(self.step))
            self.kind = visitor.kind
            result = visitor(self).visit(self.step)
        if tree.args.get("qualify"):
            context = Cells(result.context.branches + selection.branches)
            return Trace(context if all_context else result.contributions, context, result.distinct)
        return result

    def projection(self, tree, index, all_context):
        inputs = {name: self.context.datasets[key] for name, key in self.dataset.dependencies.items()}
        try:
            layout = dataset_projection(tree, inputs, self.dataset.columns)
        except UnsupportedReshape as error:
            raise Coverage(str(error)) from error
        definition = layout.definitions()[index]
        self.expression = definition["expression"]
        self.calculation = {
            "operation": "column" if definition["passthrough"] else "expression",
            "selection": [item["expression"] for item in definition["selection"]],
        }
        if not layout.table:
            if volatile_call(layout.fields[index].this):
                name = self.dataset.stored(self.dataset.columns[index]["name"])
                self.calculation["evaluated"] = sql(
                    b.value(self.lookup(self.dataset.relation, name, self.row))
                )
            return Trace(Cells(), Cells())
        data = inputs[layout.table]
        self.sources["d"] = data
        input_row = witness_row(self, data)
        rows = exp.select("*").from_(b.table(data.relation, "d")).where(b.rowid("d").eq(b.value(input_row)))

        def cells(refs):
            return self.contributions([b.column(data.stored(n), "d") for _, n in dict.fromkeys(refs)], rows)

        context = cells(ref for item in definition["selection"] for ref in item["refs"])
        refs = definition["refs"]
        if layout.fields[index].find(exp.Explode) and positioned(layout):
            position = self.dataset.witnesses["input"].get("position")
            if position is None:
                raise Coverage("This generation has no captured element positions.")
            ordinal = self.lookup(self.dataset.relation, position, self.row)
            refs, details = element_refs(self, data, layout.fields[index], input_row, ordinal)
            if details:
                self.calculation["elements"] = details
        return Trace(context if all_context else cells(refs), context)

    def split(self, step, operand):
        """Operands and their captured values, or none: the whole expression is then traced as on a plain step."""
        try:
            operands = trace_parts(self, step, VISITORS, operand)
        except (Coverage, duckdb.Error, ValueError):
            if step.target.find(exp.Window):
                raise
            return [], {}
        if not operands:
            return [], {}
        try:
            captured = values(self, step, [expression for _, expression, _ in operands])
        except (Coverage, duckdb.Error, ValueError):
            return operands, {}
        return operands, dict(zip((key for key, _, _ in operands), captured, strict=True))

    def describe(self, response):
        return describe(self, response)

    def virtual(self, query, owner, name):
        """Materialize an intermediate relation once, keyed by its owner and query."""
        key = "trace_" + digest([owner.id, sql(query), name])[:24]
        with self.context.trace_lock:
            if key in self.context.datasets:
                return self.context.datasets[key]
            data_inputs = {
                t.name: self.context.datasets[t.name]
                for t in query.find_all(exp.Table)
                if t.name in self.context.datasets
            }
            statement = {"table": key, "sql": sql(query), "bindings": {}}
            plan = plan_materialization(self.cursor, statement, data_inputs)
            try:
                self.cursor.execute(plan["sql"])
                columns, mapping, _ = publish_view(self.cursor, key, plan)
                count = self.cursor.execute(f"SELECT count(*) FROM {qi(key)}").fetchone()[0]
            except BaseException:
                # An interrupted trace must not leave tables that block the next explanation.
                with contextlib.suppress(duckdb.Error):
                    drop_relations(self.cursor, key, plan["storage"])
                raise
            data = Dataset(
                id=key,
                node=owner.node,
                port=name,
                columns=columns,
                count=count,
                run=owner.run,
                query=sql(query),
                bindings={},
                dependencies={table: data.id for table, data in data_inputs.items()},
                fingerprint=owner.fingerprint,
                status=owner.status,
                storage=plan["storage"],
                column_map=mapping,
                witnesses=plan["witnesses"],
                groups=plan["groups"],
                pivot_labels=plan.get("pivot_labels"),
                append_boundary=plan.get("append_boundary"),
            )
            with self.context.lock:
                self.context.datasets[key] = data
            return data

    def bind(self, tree):
        """Record the relations a normalized SELECT reads and point it at their storage."""
        self.sources.update(to_physical(tree, self.context.datasets))
        return tree

    def lookup(self, relation, name, row):
        """One stored value of a materialized relation, read once."""
        key = (relation, name, row)
        if key not in self.values:
            explained_row = relation == self.dataset.relation and row == self.row
            names = self.captured if explained_row and name in self.captured else [name]
            columns = ", ".join(qi(n) for n in names)
            record = self.cursor.execute(
                f"SELECT {columns} FROM {qi(relation)} WHERE rowid = ?", [row]
            ).fetchone()
            self.values.update({(relation, n, row): value for n, value in zip(names, record, strict=True)})
        return self.values[key]

    def count(self, query):
        counted = b.select_from(query.copy(), "occurrences", exp.Count(this=exp.Star()))
        return self.cursor.execute(sql(counted)).fetchone()[0]

    def recorded(self, name):
        """One stored value of the explained row, as a subquery keeping its exact DuckDB type."""
        position = exp.EQ(this=b.rowid(), expression=exp.Literal.number(int(self.row)))
        query = exp.select(b.column(name)).from_(b.table(self.dataset.relation), copy=False)
        return query.where(position, copy=False).subquery(copy=False)

    def pinned(self, query, names, alias, conditions=()):
        """Rows of a query whose named columns hold the explained row's public values in order,
        and that meet the other conditions."""
        stored = [self.dataset.stored(c["name"]) for c in self.dataset.columns]
        conditions = list(conditions)
        if not conditions and len(names) <= SCALAR_MATCHES:
            # Every candidate row is compared, which scalar values do fastest.
            return b.select_from(query, alias).where(
                b.every(
                    b.same(b.column(name), self.recorded(column))
                    for name, column in zip(names, stored, strict=True)
                ),
                copy=False,
            )
        # Conditions such as witnesses leave few candidates. On wide rows, DuckDB plans one
        # joined row far faster than a scalar subquery per column, whose planning grows
        # faster than their number: a few hundred took minutes.
        position = exp.EQ(this=b.rowid(), expression=exp.Literal.number(int(self.row)))
        recorded = exp.select(
            *(b.column(column).as_(name, quoted=True) for column, name in zip(stored, names, strict=True))
        ).from_(b.table(self.dataset.relation), copy=False)
        equal = [b.same(b.column(name, alias), b.column(name, RECORDED)) for name in names]
        return (
            exp.select(exp.Column(this=exp.Star(), table=b.identifier(alias)))
            .from_(query.subquery(alias, copy=False), copy=False)
            .join(
                recorded.where(position, copy=False).subquery(RECORDED, copy=False),
                join_type="cross",
                copy=False,
            )
            .where(b.every([*equal, *conditions]), copy=False)
        )

    def identified(self, step):
        """Whether captured witnesses alone identify the explained row's input occurrences.

        Every relation the step reads has a witness, and only those relations produce rows:
        each output row then comes from exactly one combination of their rows, so comparing
        output values, as wide as the node, adds nothing.
        """
        witnesses = self.dataset.witnesses
        if not self.sources or not all(
            witnesses.get(alias, {}).get("dataset") == data.id for alias, data in self.sources.items()
        ):
            return False
        tree = step.tree
        if any(tree.args.get(k) for k in ("laterals", "distinct", "group", "qualify")):
            return False
        items = [tree.args.get("from_"), *tree.args.get("joins", [])]
        return len(items) == len(self.sources) and all(
            item is not None
            and isinstance(item.this, exp.Table)
            and item.this.alias_or_name in self.sources
            and not any(item.this.args.get(k) for k in ("pivots", "joins", "laterals", "sample"))
            for item in items
        )

    def witnesses(self, row_names):
        """Conditions pinning each relation's row identity to the explained row's captured witness."""
        return [
            b.same(
                b.column(row_names[alias]),
                b.value(self.lookup(self.dataset.relation, witness["column"], self.row)),
            )
            for alias, witness in self.dataset.witnesses.items()
            if alias in row_names
        ]

    def matched(self, step, additions, row_names):
        """Candidate rows of the step whose output values and witnesses match the explained row."""
        candidates = b.project(step.base, [*(p.copy() for p in step.projections), *additions])
        return self.pinned(candidates, step.names, "candidates", self.witnesses(row_names))

    def first_columns(self):
        """One column per source, standing for whole rows when no column is referenced."""
        return [
            b.column(data.stored(data.columns[0]["name"]), alias)
            for alias, data in self.sources.items()
            if data.columns
        ]

    def referenced(self, columns):
        """Source columns, each once, in order."""
        seen = set()
        for column in columns:
            key = (column.table, column.name)
            if column.table in self.sources and column.name != "*" and key not in seen:
                seen.add(key)
                yield column

    @staticmethod
    def original_column(data, name):
        """The public name of a stored column."""
        return next((original for original, stored in data.column_map.items() if stored == name), name)

    @staticmethod
    def contribution(data, row_id, name, value):
        """Projections yielding contribution records, in the column order Lineage.page reads."""
        records = {
            "dataset": b.value(data.id),
            "node": b.value(data.node),
            "port": b.value(data.port),
            "row_id": row_id,
            "column_name": b.value(name),
            "value": exp.Anonymous(this="to_json", expressions=[value]),
            "source": b.value(lineage_source(data)),
        }
        return [expression.as_(alias, copy=False) for alias, expression in records.items()]

    def contributions(self, columns, query):
        """Contributions of columns over the rows a step query selects."""
        # A query reading one relation selects each of its rows once; a join can repeat them.
        source = query.args.get("from_")
        once = (
            source is not None
            and isinstance(source.this, exp.Table)
            and not any(source.this.args.get(k) for k in ("pivots", "joins", "laterals", "sample"))
            and not any(query.args.get(k) for k in ("joins", "laterals"))
        )
        branches = []
        for column in self.referenced(columns):
            data = self.sources[column.table]
            name = self.original_column(data, column.name)
            records = self.contribution(data, b.rowid(column.table), name, column.copy())
            rows = b.project(query, records).where(b.not_null(b.rowid(column.table)), copy=False)
            branches.append(Branch(rows, data.id, name, once))
        return Cells(tuple(branches))

    def from_matched(self, columns, matched, row_names, lists=False, predicate=None):
        """Contributions of columns from the stored rows whose identities matched rows captured."""
        branches = []
        for column in self.referenced(columns):
            alias, name = column.table, column.name
            data = self.sources[alias]
            identity = b.column(row_names[alias])
            if lists:
                identity = exp.Unnest(expressions=[identity])
            identities = b.select_from(matched.copy(), "witnesses", identity.as_("rid", copy=False))
            conditions = [b.rowid("d").isin(query=identities, copy=False)]
            if predicate:
                conditions.append(predicate(alias))
            original = self.original_column(data, name)
            records = self.contribution(data, b.rowid("d"), original, b.column(name, "d"))
            rows = exp.select(*records).from_(b.table(data.relation, "d"), copy=False)
            # Stored rows are selected by identity: each yields one record.
            branches.append(Branch(rows.where(*conditions, copy=False), data.id, original, True))
        return Cells(tuple(branches))
