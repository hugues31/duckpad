"""Trace set membership by aligned tuple, append boundary or captured input occurrence."""

from sqlglot import exp

from ..reshape import identifier_key, set_branches, set_inputs
from ..sqlast import sql
from ..util import qi
from . import builders as b
from .coverage import Coverage
from .step import Branch, Cells, Trace, Visitor


def aligned_names(data, output, by_name):
    names = [c["name"] for c in data.columns]
    if not by_name:
        return names
    lookup = {identifier_key(name): name for name in names}
    return [lookup.get(identifier_key(c["name"])) for c in output.columns]


def aligned_value(data, source, output_type, types):
    if source is None:
        return exp.Null()
    value = b.column(data.stored(source), "d")
    return value if types[source] == output_type else exp.cast(value, output_type, dialect="duckdb")


def equal_tuple(data, output, names):
    """Compare the complete input tuple d to the stored output o using DuckDB's output types."""
    types = {c["name"]: c["type"] for c in data.columns}
    return b.every(
        b.same(
            aligned_value(data, source, column["type"], types), b.column(output.stored(column["name"]), "o")
        )
        for source, column in zip(names, output.columns, strict=True)
    )


def matching_inputs(data, output, names, row):
    return (
        exp.select(b.rowid("d"))
        .from_(b.table(data.relation, "d"))
        .join(b.table(output.relation, "o"), on=equal_tuple(data, output, names))
        .where(b.rowid("o").eq(b.value(row)))
    )


def require_unique_input(cursor, rows, tree):
    records = cursor.execute(sql(rows.limit(2))).fetchall()
    if not records:
        raise Coverage(f"No stored input occurrence matches the selected {tree.key.upper()} ALL tuple.")
    if len(records) > 1:
        raise Coverage(f"{tree.key.upper()} ALL has no captured pairing of duplicate input occurrences.")


def check_text_representative(tracer, rows, data, source, output):
    """Collations can collapse differently spelled values into one stored representative."""
    if source is None or output["type"] != "VARCHAR":
        return
    value = exp.cast(b.column(data.stored(source), "d"), "VARCHAR")
    recorded = b.column(tracer.dataset.stored(output["name"]), "o")
    different = exp.NullSafeNEQ(
        this=exp.func("encode", value, dialect="duckdb"),
        expression=exp.func("encode", recorded, dialect="duckdb"),
    )
    if tracer.cursor.execute(sql(rows.where(different).limit(1))).fetchone():
        raise Coverage(
            "The collation grouped different spellings. The stored result has no witness for the selected spelling."
        )


class SetOperationVisitor(Visitor):
    def visit(self, tree, index, all_context=False):
        tracer = self.tracer
        tracer.kind = tree.key
        tracer.expression = tree.key.upper() + " · " + tracer.dataset.columns[index]["name"]
        bag = tree.args.get("distinct") is False
        append = bag and isinstance(tree, exp.Union)
        operator = (
            tree.key.upper() + (" ALL" if bag else "") + (" BY NAME" if tree.args.get("by_name") else "")
        )
        tracer.calculation = {"operation": "column", **({} if append else {"selection": [operator]})}
        inputs = set_inputs(tree, tracer.context.datasets)
        boundary = tracer.dataset.append_boundary
        if bag and not append and not inputs:
            raise Coverage(f"{tree.key.upper()} ALL lineage requires two complete materialized inputs.")
        if append and (not inputs or (boundary is None and not tracer.dataset.witnesses)):
            raise Coverage(
                "Set operations with ALL need a captured append boundary or input row identities. This generation has neither."
            )
        queries, contexts = [], []
        for side, query in set_branches(tree):
            data = inputs[side] if inputs else tracer.virtual(query, tracer.dataset, side)
            witness = tracer.dataset.witnesses.get(side)
            if witness:
                row = tracer.lookup(tracer.dataset.relation, witness["column"], tracer.row)
                if row is None:
                    continue
            elif append:
                if (tracer.row < boundary) != (side == "left"):
                    continue
                row = tracer.row if side == "left" else tracer.row - boundary
            tracer.sources[side] = data
            names = aligned_names(data, tracer.dataset, tree.args.get("by_name"))
            rows = exp.select(b.rowid("d")).from_(b.table(data.relation, "d"))
            compared = isinstance(tree, exp.Except) and side == "right"
            if witness or append:
                rows.where(b.rowid("d").eq(b.value(row)), copy=False)
            elif not compared:
                rows = matching_inputs(data, tracer.dataset, names, tracer.row)
                if bag:
                    require_unique_input(tracer.cursor, rows, tree)
                check_text_representative(tracer, rows, data, names[index], tracer.dataset.columns[index])
            # An intersected row carries the left spelling. The paired right
            # cell can establish membership under a collation without supplying that spelling.
            matching_spelling = True
            if (
                witness
                and side == "right"
                and not append
                and tracer.dataset.columns[index]["type"] == "VARCHAR"
            ):
                source = names[index]
                matching_spelling = tracer.cursor.execute(
                    f"SELECT CAST({qi(data.stored(source))} AS VARCHAR) FROM {qi(data.relation)} WHERE rowid=?",
                    [row],
                ).fetchone()[0] == tracer.lookup(
                    tracer.dataset.relation,
                    tracer.dataset.stored(tracer.dataset.columns[index]["name"]),
                    tracer.row,
                )
            # Other fields of the matching tuple determine membership even when
            # the explained field was padded with NULL on this side.
            for position, name in enumerate(names):
                if name is None:
                    continue
                value_input = position == index and not compared and matching_spelling
                if append and not value_input:
                    continue
                records = tracer.contribution(
                    data, b.rowid("d"), name, b.column(data.stored(name), "d"), data.source
                )
                branch = Branch(b.project(rows, records), data.id, name, True)
                (queries if value_input else contexts).append(branch)
        context = Cells(tuple(contexts))
        return Trace(context if all_context else Cells(tuple(queries)), context)
