"""Recognize table-reading LATERAL relations and order their output occurrences."""

from dataclasses import dataclass

from sqlglot import exp

from .conditional import CONDITIONALS
from .expansion_sql import public_order
from .reshape import only, plain_table
from .sqlast import is_volatile
from .util import uid


@dataclass
class LateralRead:
    tree: exp.Select
    outer: exp.Table
    inner: exp.Table
    select: exp.Select
    lateral: exp.Lateral

    @property
    def aggregate(self):
        return self.select.find(exp.AggFunc) is not None

    @property
    def predicate(self):
        where = self.select.args.get("where")
        return where.this if where else exp.true()

    def break_ties(self):
        """Make an inner page select the same occurrences at capture and replay.

        Only the LIMIT needs a deterministic order. The output keeps DuckDB's
        native order: a trace pairs equal results of one outer occurrence with
        its inner occurrences by position, which needs no sorted storage.
        """
        resolve_order(self.select)
        resolve_order(self.tree)
        if self.select.args.get("limit"):
            self.select.order_by(self.inner_id(), copy=False)

    def inner_id(self):
        return exp.column("rowid", table=self.inner.alias_or_name, quoted=True)

    def expose_inner(self):
        """Project the inner identity of each produced row for a trace-time replay."""
        hidden = uid("__dp_inner_")
        self.select.append("expressions", self.inner_id().as_(hidden, quoted=True))
        return exp.column(hidden, table=self.lateral.alias_or_name, quoted=True)


def resolve_order(select):
    """Expand output aliases before replacing a projection during replay."""
    order = select.args.get("order")
    if not order:
        return
    public_order(select, len(select.expressions))
    fields = {e.alias_or_name: e.unalias() for e in select.expressions}

    def expand(column):
        if isinstance(column, exp.Column) and not column.table and column.name in fields:
            return fields[column.name].copy()
        return column

    for key in order.expressions:
        term = key.this
        if isinstance(term, exp.Literal) and term.is_int:
            value = select.expressions[int(term.this) - 1].unalias().copy()
        else:
            value = term.transform(expand)
        # A constant projected under an alias is a value, even if its integer
        # spelling would become a positional reference in a new ORDER BY.
        if isinstance(value, exp.Literal) and value.is_int:
            value = exp.cast(value, "HUGEINT", dialect="duckdb")
        key.set("this", value)


def lateral_read(tree):
    if not isinstance(tree, exp.Select) or not only(tree, "expressions", "from_", "joins", "order"):
        return None
    joins = tree.args.get("joins") or []
    if len(joins) != 1 or not tree.args.get("from_"):
        return None
    join = joins[0]
    lateral = join.this
    if not (
        isinstance(lateral, exp.Lateral)
        and isinstance(lateral.this, exp.Subquery)
        and lateral.alias
        and not lateral.alias_column_names
        and only(join, "this", "side", "kind", "on")
        and join.side in {"", "LEFT"}
        and join.kind in {"", "CROSS", "INNER", "OUTER"}
        and join.args.get("on") in (None, exp.true())
    ):
        return None
    select = lateral.this.this
    if not isinstance(select, exp.Select) or not select.args.get("from_"):
        return None
    outer, inner = tree.args["from_"].this, select.args["from_"].this
    if (
        not all(map(plain_table, (outer, inner)))
        or len({outer.alias_or_name, inner.alias_or_name, lateral.alias}) != 3
        or not only(select, "expressions", "from_", "where", "order", "limit")
        or len(list(tree.find_all(exp.Select))) != 2
        or is_volatile(tree)
        or tree.find(exp.Window, exp.Unnest, exp.Explode, exp.Columns, exp.Anonymous, *CONDITIONALS)
        or any(field.find(exp.AggFunc) for field in tree.expressions)
    ):
        return None
    # Value lineage of an ungrouped aggregate uses the same member rules as
    # scalar subqueries. Mixed aggregate expressions need individual operand rules.
    if select.find(exp.AggFunc):
        if select.args.get("order") or select.args.get("limit"):
            return None
        if any(not isinstance(field.unalias(), exp.Column) for field in tree.expressions):
            return None
        for field in select.expressions:
            value = field.unalias()
            if isinstance(value, exp.Count) and (value.this is None or isinstance(value.this, exp.Star)):
                continue
            if not (
                isinstance(value, (exp.Sum, exp.Avg, exp.Count, exp.Min, exp.Max))
                and isinstance(value.this, exp.Column)
                and value.this.table == inner.alias_or_name
                and not value.expressions
            ):
                return None
    return LateralRead(tree, outer, inner, select, lateral)
