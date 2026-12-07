"""Recognize SQL shapes for which the input occurrence or pivot group is identifiable."""

from sqlglot import exp


def only(node, *keys):
    return all(key in keys or not value for key, value in node.args.items())


def star_select(query, *clauses):
    return (
        isinstance(query, exp.Select)
        and query.expressions == [exp.Star()]
        and query.args.get("from_") is not None
        and only(query, "expressions", "from_", *clauses)
    )


def plain_table(node):
    return isinstance(node, exp.Table) and isinstance(node.this, exp.Identifier) and simple_relation(node)


def filtering_join(tree):
    """The single SEMI/ANTI predicate of a projection that preserves left occurrences."""
    joins = tree.args.get("joins") or []
    if not (
        isinstance(tree, exp.Select)
        and only(tree, "expressions", "from_", "joins", "where", "order", "limit", "offset")
        and tree.args.get("from_")
        and plain_table(tree.args["from_"].this)
        and len(joins) == 1
        and joins[0].kind in ("SEMI", "ANTI")
        and plain_table(joins[0].this)
        and only(joins[0], "this", "kind", "on", "using", "method")
        and (joins[0].args.get("on") or joins[0].args.get("using") or joins[0].method == "NATURAL")
        and not tree.find(exp.Window, exp.Subquery, exp.Pivot)
        # Re-evaluate only known deterministic functions against the captured inputs.
        and all(
            isinstance(f, (exp.And, exp.Or, exp.Cast, exp.Coalesce, exp.Abs, exp.Lower, exp.Upper))
            for f in tree.find_all(exp.Func)
        )
    ):
        return None
    return joins[0]


def simple_relation(node, *clauses):
    alias = node.args.get("alias")
    return only(node, "this", "alias", *clauses) and (not alias or not alias.columns)


def set_branches(tree):
    """DuckDB aligns a chain of like UNION ALL operands to one common schema."""

    def leaves(node):
        if (
            isinstance(node, exp.Union)
            and node.args.get("distinct") is False
            and node.args.get("by_name") == tree.args.get("by_name")
            and only(node, "this", "expression", "by_name", "distinct")
        ):
            yield from leaves(node.this)
            yield from leaves(node.expression)
        else:
            yield node

    if isinstance(tree, exp.Union) and tree.args.get("distinct") is False:
        branches = [*leaves(tree.this), *leaves(tree.expression)]
        if len(branches) > 2:
            return [(f"input_{i + 1}", branch) for i, branch in enumerate(branches)]
    return [("left", tree.this), ("right", tree.expression)]


def set_inputs(tree, datasets):
    if not isinstance(tree, exp.SetOperation) or not only(
        tree, "this", "expression", "distinct", "by_name", "order", "limit", "offset"
    ):
        return None
    inputs = {}
    for side, query in set_branches(tree):
        if not star_select(query):
            return None
        table = query.args["from_"].this
        if not plain_table(table) or table.name not in datasets:
            return None
        inputs[side] = datasets[table.name]
    return inputs


def dedup_window(tree):
    """The winner and its comparison columns for the palette's QUALIFY form."""
    if not star_select(tree, "qualify") or not plain_table(tree.args["from_"].this):
        return None
    qualify = tree.args.get("qualify")
    if (
        not qualify
        or not isinstance(qualify.this, exp.EQ)
        or qualify.this.expression != exp.Literal.number(1)
    ):
        return None
    window = qualify.this.this
    if not isinstance(window, exp.Window) or not isinstance(window.this, exp.RowNumber):
        return None
    keys, order = window.args.get("partition_by"), window.args.get("order")
    if keys and order and all(simple_column(c) for c in [*keys, *(o.this for o in order.expressions)]):
        return window
    return None


def simple_column(column):
    return isinstance(column, exp.Column) and isinstance(column.this, exp.Identifier) and not column.table


def reshape_input(tree):
    """A simplified reshape statement or a standard reshape on the sole input of SELECT *."""
    if isinstance(tree, exp.Pivot) and tree.this is not None and not tree.args.get("with_"):
        return tree.this, tree
    if not star_select(tree, "order", "limit", "offset"):
        return None
    source = tree.args["from_"].this
    pivots = source.args.get("pivots") or []
    if len(pivots) == 1 and simple_relation(source, "pivots"):
        return source, pivots[0]
    return None


def identifier_key(name):
    # DuckDB folds ASCII letters only, including inside quoted identifiers.
    return name.lower() if name.isascii() else name.translate(_ASCII_LOWER)


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
