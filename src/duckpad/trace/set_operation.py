"""Trace set membership by aligned tuple, append boundary, captured input occurrence or occurrence rank."""

from sqlglot import exp

from ..reshape import identifier_key, set_branches, set_inputs
from ..sql_operations import set_operation
from ..sqlast import sql
from ..util import qi
from . import builders as b
from .coverage import Ambiguous, Coverage, OutsideCellLineage
from .step import Branch, Cells, Trace, Visitor


def aligned_names(data, output, by_name):
    names = [c["name"] for c in data.columns]
    if not by_name:
        return names
    lookup = {identifier_key(name): name for name in names}
    return [lookup.get(identifier_key(c["name"])) for c in output.columns]


def aligned_value(data, source, output_type, types, alias="d"):
    if source is None:
        return exp.Null()
    value = b.column(data.stored(source), alias)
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


class Pairing:
    """Pair equal occurrences of INTERSECT ALL and EXCEPT ALL over their stored rows.

    The run stores the native result. Equal occurrences are interchangeable, so one
    fixed rule pairs them, in rowid order within each equal tuple:

    - INTERSECT ALL: the k-th output occurrence is the k-th left and the k-th right occurrence.
    - EXCEPT ALL: right occurrences cancel the first left occurrences; the output keeps the
      last ones, in order.

    DuckDB returns left rows. Under a collation, an output row keeps the spelling of its
    left occurrence, so the left input is paired by exact value and binary text. The right
    input is paired by DuckDB's equality, which the collations of the output columns apply.
    Each query scans the relations for the tuples of the selected rows only.
    """

    def __init__(self, tree, output, inputs):
        self.output, self.inputs = output, inputs
        self.difference = isinstance(tree, exp.Except)
        self.names = {
            side: aligned_names(data, output, tree.args.get("by_name")) for side, data in inputs.items()
        }

    def values(self, side, alias):
        """The tuple of an input aligned to the output types, or of the output when side is None."""
        if side is None:
            return [b.column(self.output.stored(c["name"]), alias) for c in self.output.columns]
        data = self.inputs[side]
        types = {c["name"]: c["type"] for c in data.columns}
        return [
            aligned_value(data, source, column["type"], types, alias)
            for source, column in zip(self.names[side], self.output.columns, strict=True)
        ]

    def equal(self, side, left, right):
        """SQL comparing two aligned tuples as the given input is paired."""
        conditions = []
        for a, c, column in zip(left, right, self.output.columns, strict=True):
            if side == "left" and column["type"] == "VARCHAR":
                # The C collation compares bytes, whatever the column or default collation.
                a, c = (exp.Collate(this=e, expression=exp.Var(this="c")) for e in (a, c))
            conditions.append(b.same(a, c))
        return sql(b.every(conditions))

    def pairs(self, side, selected, of_output):
        """SQL pairing `input` rows of one side with `output` rows, for the tuples of the selected rows.

        `selected` yields row identities of the output, or of that input when `of_output` is false.
        """
        data, out = self.inputs[side], qi(self.output.relation)
        relation = out if of_output else qi(data.relation)
        chosen = self.values(None if of_output else side, "s")
        # Each tuple is represented by its first output occurrence; an input tuple absent
        # from the output has no pair.
        representatives = (
            f"SELECT min(p.rowid) AS rep FROM {relation} s JOIN {out} p "
            f"ON {self.equal(side, chosen, self.values(None, 'p'))} "
            f"WHERE s.rowid IN ({selected}) GROUP BY s.rowid"
        )
        ranked = (
            "SELECT {0}.rowid AS rid, r.rowid AS rep, "
            "row_number() OVER (PARTITION BY r.rowid ORDER BY {0}.rowid) AS n, "
            "count(*) OVER (PARTITION BY r.rowid) AS total "
            "FROM {1} {0} JOIN {2} r ON {3} WHERE r.rowid IN (SELECT rep FROM representatives)"
        )
        occurrences = ranked.format(
            "d", qi(data.relation), out, self.equal(side, self.values(side, "d"), self.values(None, "r"))
        )
        results = ranked.format(
            "o", out, out, self.equal(side, self.values(None, "o"), self.values(None, "r"))
        )
        # EXCEPT ALL keeps the last left occurrences of each tuple.
        shift = " + (i.total - o.total)" if self.difference else ""
        return (
            f"WITH representatives AS ({representatives}), occurrences AS ({occurrences}), "
            f"results AS ({results}) SELECT i.rid AS input, o.rid AS output FROM occurrences i "
            f"JOIN results o ON i.rep = o.rep AND i.n = o.n{shift}"
        )

    def input_row(self, cursor, side, row):
        """The occurrence of one input paired with an output row, or None."""
        query = f"SELECT input FROM ({self.pairs(side, int(row), True)}) paired WHERE output = {int(row)}"
        record = cursor.execute(query).fetchone()
        return record and record[0]

    def output_rows(self, side, rows):
        """SQL yielding the output rows paired with the input rows that `rows` yields."""
        return f"SELECT output AS rowid FROM ({self.pairs(side, rows, False)}) paired WHERE input IN ({rows})"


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
        raise Ambiguous(
            "The collation grouped different spellings. The stored result has no witness for the selected spelling."
        )


class SetOperationVisitor(Visitor):
    def visit(self, tree, index, all_context=False):
        tracer = self.tracer
        tracer.kind = set_operation(tree)
        keyword = tracer.kind.upper()
        tracer.expression = keyword + " · " + tracer.dataset.columns[index]["name"]
        bag = tree.args.get("distinct") is False
        append = bag and isinstance(tree, exp.Union)
        operator = keyword + (" ALL" if bag else "") + (" BY NAME" if tree.args.get("by_name") else "")
        tracer.calculation = {"operation": "column", **({} if append else {"selection": [operator]})}
        inputs = set_inputs(tree, tracer.context.datasets)
        boundary = tracer.dataset.append_boundary
        if bag and not append and not inputs:
            raise Coverage(f"{keyword} ALL lineage requires two complete materialized inputs.")
        if append and (not inputs or (boundary is None and not tracer.dataset.witnesses)):
            raise OutsideCellLineage(
                "Set operations with ALL need a captured append boundary or input row identities. This generation has neither."
            )
        pairing = None
        if bag and not append and not tracer.dataset.witnesses:
            # Generations captured before trace-time pairing carry their pairs as witnesses.
            pairing = Pairing(tree, tracer.dataset, inputs)
        queries, contexts = [], []
        for side, query in set_branches(tree):
            data = inputs[side] if inputs else tracer.virtual(query, tracer.dataset, side)
            witness = tracer.dataset.witnesses.get(side)
            compared = isinstance(tree, exp.Except) and side == "right"
            row = None
            if witness:
                row = tracer.lookup(tracer.dataset.relation, witness["column"], tracer.row)
                if row is None:
                    continue
            elif append:
                if (tracer.row < boundary) != (side == "left"):
                    continue
                row = tracer.row if side == "left" else tracer.row - boundary
            elif pairing and not compared:
                row = pairing.input_row(tracer.cursor, side, tracer.row)
                if row is None:
                    raise Coverage(f"No stored input occurrence pairs with this {keyword} ALL row.")
            tracer.sources[side] = data
            names = aligned_names(data, tracer.dataset, tree.args.get("by_name"))
            rows = exp.select(b.rowid("d")).from_(b.table(data.relation, "d"))
            if row is not None:
                rows.where(b.rowid("d").eq(b.value(row)), copy=False)
            elif not compared:
                rows = matching_inputs(data, tracer.dataset, names, tracer.row)
                check_text_representative(tracer, rows, data, names[index], tracer.dataset.columns[index])
            # An intersected row carries the left spelling. The paired right
            # cell can establish membership under a collation without supplying that spelling.
            matching_spelling = True
            if (
                row is not None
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
                records = tracer.contribution(data, b.rowid("d"), name, b.column(data.stored(name), "d"))
                branch = Branch(b.project(rows, records), data.id, name, True)
                (queries if value_input else contexts).append(branch)
        context = Cells(tuple(contexts))
        return Trace(context if all_context else Cells(tuple(queries)), context)
