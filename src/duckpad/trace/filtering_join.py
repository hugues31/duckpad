"""Follow a filtering join using its returned occurrence and immutable comparison input."""

from sqlglot import exp

from ..sqlast import sql
from ..util import qi
from . import builders as b
from .coverage import OutsideCellLineage
from .step import Cells, Trace


def verdict(kind):
    return "At least one comparison row matches" if kind == "SEMI" else "No comparison row matches"


class FilteringJoin:
    def __init__(self, tree, join, data, sources):
        self.left = tree.args["from_"].this
        self.right = join.this
        self.kind = join.kind
        self.on = join.args["on"]
        left = self.left.alias_or_name
        witness = data.witnesses.get(left)
        if not witness or witness["dataset"] != sources[left].id:
            raise OutsideCellLineage(
                "This SEMI/ANTI join generation has no captured left row identity. "
                "Recompute the node to distinguish equal occurrences."
            )
        self.witness = witness["column"]

    def matches(self, selected, condition):
        """Project the matching pairs for just the occurrence(s) being traced."""
        return exp.select(selected).from_(self.left).join(self.right, on=self.on).where(condition)

    def origin(self, tracer, step):
        left, right = self.left.alias_or_name, self.right.alias_or_name
        row = tracer.lookup(tracer.dataset.relation, self.witness, tracer.row)
        pinned = b.rowid(left).eq(b.value(row))
        returned = exp.select("*").from_(self.left).where(pinned)
        compared = exp.select("*").from_(self.right)
        if self.kind == "SEMI":
            compared.where(b.rowid(right).isin(query=self.matches(b.rowid(right), pinned)), copy=False)
        # For ANTI the complete right comparison columns establish absence, even
        # when the comparison is UNKNOWN. They never supply the projected value.
        right_conditions = [c for c in step.conditions if c.table == right]
        left_conditions = [c for c in step.conditions if c.table == left]
        if self.kind == "ANTI" and tracer.sources[left].id == tracer.sources[right].id:
            covered = {c.name for c in right_conditions}
            left_conditions = [c for c in left_conditions if c.name not in covered]
        context = Cells(
            tracer.contributions(left_conditions, returned).branches
            + tracer.contributions(right_conditions, compared).branches
        )
        return Trace(context if step.all_context else tracer.contributions(step.columns, returned), context)

    def output_rows(self, data, inputs):
        """Map selected row IDs from either role to the stored output IDs."""
        left, right = self.left.alias_or_name, self.right.alias_or_name
        candidates = []
        if rows := inputs.get(left):
            candidates.append(rows)
        if self.kind == "SEMI" and (rows := inputs.get(right)):
            selected = b.rowid(right).isin(query=exp.maybe_parse(rows, dialect="duckdb"))
            candidates.append(sql(self.matches(b.rowid(left), selected)))
        ids = " UNION ALL ".join(candidates)
        where = f"{qi(self.witness)} IN ({ids})" if ids else "FALSE"
        return f"SELECT rowid FROM {qi(data.relation)} WHERE {where}"
