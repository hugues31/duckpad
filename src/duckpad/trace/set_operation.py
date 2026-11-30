"""Trace append occurrences by captured boundary and distinct membership by the aligned tuple."""

from sqlglot import exp

from ..reshape import identifier_key, union_inputs
from . import builders as b
from .coverage import Coverage
from .step import Branch, Cells, Trace, Visitor


class SetOperationVisitor(Visitor):
    def visit(self, tree, index):
        tracer = self.tracer
        tracer.kind = tree.key
        tracer.expression = tree.key.upper() + " · " + tracer.dataset.columns[index]["name"]
        if isinstance(tree, exp.Union):
            tracer.calculation = {"operation": "column"}
        append = tree.args.get("distinct") is False
        inputs = union_inputs(tree, tracer.context.datasets)
        boundary = tracer.dataset.append_boundary
        if append and (not inputs or boundary is None):
            raise Coverage(
                "Set operations with ALL need a captured append boundary. This is available for insertion-ordered UNION ALL of two complete materialized tables."
            )
        queries, contexts = [], []
        for side, query in (("left", tree.this), ("right", tree.expression)):
            data = inputs[side] if inputs else tracer.virtual(query, tracer.dataset, side)
            if append:
                if (tracer.row < boundary) != (side == "left"):
                    continue
                row = tracer.row if side == "left" else tracer.row - boundary
            tracer.sources[side] = data
            types = {c["name"]: c["type"] for c in data.columns}
            names = list(types)
            if tree.args.get("by_name"):
                lookup = {identifier_key(name): name for name in names}
                names = [lookup.get(identifier_key(c["name"])) for c in tracer.dataset.columns]
            name = names[index]
            if name is None:
                continue  # DuckDB supplied NULL for an absent column.
            records = tracer.contribution(
                data, b.rowid("d"), name, b.column(data.stored(name), "d"), data.source
            )
            rows = exp.select(*records).from_(b.table(data.relation, "d"), copy=False)
            if isinstance(tree, exp.Except) and side == "right":
                contexts.append(Branch(rows, data.id, name, True))
                continue
            if append:
                rows.where(b.rowid("d").eq(b.value(row)), copy=False)
            else:
                rows.join(b.table(tracer.dataset.relation, "o"), join_type="cross", copy=False)
                rows.where(b.rowid("o").eq(b.value(tracer.row)), copy=False)
                for source, output in zip(names, tracer.dataset.columns, strict=True):
                    value = b.column(data.stored(source), "d") if source is not None else exp.Null()
                    if source is not None and types[source] != output["type"]:
                        value = exp.cast(value, output["type"], dialect="duckdb")
                    recorded = b.column(tracer.dataset.stored(output["name"]), "o")
                    rows.where(b.same(value, recorded), copy=False)
            queries.append(Branch(rows, data.id, name, True))
        return Trace(Cells(tuple(queries)), Cells(tuple(contexts)))
