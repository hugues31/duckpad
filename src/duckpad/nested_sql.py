"""Recognize single-row outer projections whose nested evidence can be read on demand."""

from dataclasses import dataclass

from sqlglot import exp

from .conditional import CONDITIONALS
from .reshape import only, plain_table
from .sqlast import has_expanding_macro, is_volatile


@dataclass
class NestedRead:
    tree: exp.Select
    outer: exp.Table
    inner: exp.Table
    select: exp.Select
    expression: exp.Expression
    kind: str
    left: exp.Expression | None
    index: int | None

    @property
    def value(self):
        return self.select.expressions[0].unalias()

    @property
    def predicate(self):
        where = self.select.args.get("where")
        return where.this if where else exp.true()


def nested_read(tree):
    """Recognize a qualified deterministic query, retaining DuckDB's native subquery."""
    if not isinstance(tree, exp.Select) or not only(tree, "expressions", "from_", "where", "order"):
        return None
    queries = list(tree.find_all(exp.Select))
    if len(queries) != 2 or not tree.args.get("from_"):
        return None
    inner = queries[1]
    if not inner.args.get("from_") or len(inner.expressions) != 1:
        return None
    outer, source = tree.args["from_"].this, inner.args["from_"].this
    if not all(map(plain_table, (outer, source))) or outer.alias_or_name == source.alias_or_name:
        return None
    if (
        is_volatile(tree)
        or has_expanding_macro(tree)
        or tree.find(exp.Window, exp.Explode, exp.Unnest, exp.Columns, exp.Anonymous)
    ):
        return None
    wrapper = inner.parent
    left = None
    if isinstance(wrapper, exp.Exists):
        kind = "exists"
    elif isinstance(wrapper, exp.Array):
        kind = "array"
    elif isinstance(wrapper, exp.Subquery) and isinstance(wrapper.parent, exp.In):
        wrapper = wrapper.parent
        kind, left = "in", wrapper.this
    elif isinstance(wrapper, exp.Subquery) and isinstance(wrapper.parent, exp.Any):
        wrapper = wrapper.parent.parent
        if not isinstance(wrapper, exp.EQ):
            return None
        kind, left = "in", wrapper.this
    elif isinstance(wrapper, exp.All) and isinstance(wrapper.parent, exp.GT):
        wrapper = wrapper.parent
        kind, left = "all", wrapper.this
    elif isinstance(wrapper, exp.Subquery):
        kind = "scalar"
    else:
        return None
    if isinstance(wrapper.parent, exp.Not):
        if kind not in {"exists", "in"}:
            return None
        wrapper = wrapper.parent
        kind = "not_" + kind
    where = tree.args.get("where")
    index = next((i for i, field in enumerate(tree.expressions) if field.unalias() is wrapper), None)
    if index is None and (kind in {"array", "scalar"} or where is None or where.this is not wrapper):
        return None
    # Conditional projections need their own selected branch. A grouped membership
    # key is exact when equality to the projected key identifies the entire group.
    if any(
        field.find(*CONDITIONALS, exp.AggFunc) for field in tree.expressions if field.unalias() is not wrapper
    ):
        return None
    value = inner.expressions[0].unalias()
    if value.find(*CONDITIONALS):
        return None
    clauses = ["expressions", "from_", "where"]
    if kind == "array":
        clauses.append("order")
    if group := inner.args.get("group"):
        if (
            index is not None
            or kind != "in"
            or group.expressions != [value]
            or any(c.table != source.alias_or_name for c in inner.find_all(exp.Column))
            or not only(group, "expressions")
        ):
            return None
        clauses.extend(("group", "having"))
    if not only(inner, *clauses) or not all(
        c.table == source.alias_or_name for c in value.find_all(exp.Column)
    ):
        return None
    if value.find(exp.AggFunc) and not (
        kind == "scalar"
        and isinstance(value, (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Count))
        and isinstance(value.this, exp.Column)
        and not value.expressions
    ):
        return None
    return NestedRead(tree, outer, source, inner, wrapper, kind, left, index)
