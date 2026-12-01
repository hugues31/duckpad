"""Execution-time evidence for random, UUID and clock calls in scalar SELECTs."""

from sqlglot import exp

from .reshape import identifier_key, only, plain_table
from .reshape_columns import unalias
from .sqlast import is_volatile, volatile_call
from .util import uid

# Hoisting a call through CASE or COALESCE could evaluate a skipped branch.
EAGER = (exp.Paren, exp.Cast, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.DPipe)


def scalar_projection(tree):
    if (
        not isinstance(tree, exp.Select)
        or not only(tree, "expressions", "from_", "joins", "where", "order", "limit", "offset")
        or tree.find(
            exp.AggFunc, exp.Window, exp.Subquery, exp.Explode, exp.Columns, exp.Lambda, exp.PositionalColumn
        )
        or any(
            not plain_table(clause.this)
            for clause in [tree.args.get("from_"), *tree.args.get("joins", [])]
            if clause
        )
        or any(j.kind in ("ANTI", "SEMI") for j in tree.args.get("joins", []))
        or any(is_volatile(clause) for clause in tree.iter_expressions() if clause.arg_key != "expressions")
    ):
        return False
    aliases = {identifier_key(table.alias_or_name) for table in tree.find_all(exp.Table)}
    if any(not c.table and identifier_key(c.name) in aliases for c in tree.find_all(exp.Column)):
        # A reference to the complete row must see only its public fields.
        return False
    if any(not isinstance(star.parent, (exp.Select, exp.Column)) for star in tree.find_all(exp.Star)):
        return False
    for field in tree.expressions:
        target = unalias(field)
        for call in filter(volatile_call, target.walk()):
            node = call
            while node is not target:
                node = node.parent
                if not isinstance(node, EAGER):
                    return False
    return True


def capture_values(augmented, columns):
    """Reuse the public cell for a bare call. A nested call feeds the public
    expression and a private column from the same DuckDB projection slot.
    """
    captures = [[] for _ in columns]
    draws = []
    for field, names in zip(augmented.expressions, captures, strict=False):
        target = unalias(field)
        if volatile_call(target):
            names.append(None)
            continue
        for call in list(filter(volatile_call, target.dfs())):
            name = uid("__dp_draw_")
            draws.append(call.copy().as_(name, quoted=True))
            call.replace(exp.column(name, quoted=True))
            names.append(name)
    if not draws:
        return augmented, captures

    # WHERE and JOIN determine the input rows. ORDER/LIMIT see the final
    # computed values, including an ORDER BY alias for a volatile result.
    inner = exp.select(*draws)
    for clause in ("from_", "joins", "where"):
        inner.set(clause, augmented.args.pop(clause, None))
    inputs = {}
    for column in list(augmented.find_all(exp.Column)):
        if column.table:
            key = (column.table, column.name)
            if key not in inputs:
                inputs[key] = uid("__dp_arg_")
                inner.append("expressions", column.copy().as_(inputs[key], quoted=True))
            column.replace(exp.column(inputs[key], quoted=True))
    augmented.from_(inner.subquery(), copy=False)
    for draw in draws:
        augmented.append("expressions", exp.column(draw.alias, quoted=True))
    return augmented, captures
