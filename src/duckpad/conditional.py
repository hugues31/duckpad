"""SQL predicates and result expressions of short-circuiting scalar branches."""

from sqlglot import exp

CONDITIONALS = (exp.Case, exp.If, exp.Coalesce, exp.Nullif)


def branches(node):
    """Ordered WHEN/value pairs and the value returned if none passes."""
    if isinstance(node, exp.Case):
        return [
            (node.this.eq(arm.this) if node.this is not None else arm.this, arm.args["true"])
            for arm in node.args["ifs"]
        ], node.args.get("default") or exp.Null()
    if isinstance(node, exp.If):
        return [(node.this, node.args["true"])], node.args.get("false") or exp.Null()
    if isinstance(node, exp.Nullif):
        return [(node.this.eq(node.expression), exp.Null())], node.this
    values = [node.this, *node.expressions]
    return [(v.is_(exp.Null()).not_(), v) for v in values[:-1]], values[-1]


def branch_index(arms):
    return exp.Case(
        ifs=[exp.If(this=p.copy(), true=exp.Literal.number(i)) for i, (p, _) in enumerate(arms)],
        default=exp.Literal.number(len(arms)),
    )
