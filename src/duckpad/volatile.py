"""Execution-time evidence for random, UUID and clock calls in scalar SELECTs."""

from sqlglot import exp

from .conditional import branches
from .reshape import identifier_key, only, plain_table
from .reshape_columns import unalias
from .sqlast import has_expanding_macro, is_volatile, volatile_call
from .util import uid

# Hoisting a call through CASE or COALESCE could evaluate a skipped branch.
EAGER_TERMS = (
    exp.Paren,
    exp.Cast,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Mod,
    exp.Neg,
    exp.DPipe,
    exp.TimestampTrunc,
    exp.DateTrunc,
    exp.Extract,
    exp.Year,
    exp.Month,
    exp.Day,
    exp.TimeToStr,
    exp.TimeToUnix,
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.DataType,
    exp.DataTypeParam,
    exp.Interval,
    exp.Var,
)


COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)


def draw_comparison(target):
    return isinstance(target, COMPARISONS) and is_volatile(target)


def draw_sum(tree):
    """SUM of a non-null draw takes one draw per member of a deterministic group."""
    if not isinstance(tree, exp.Select) or not only(tree, "expressions", "from_", "group", "where", "order"):
        return False
    if not tree.args.get("from_") or not plain_table(tree.args["from_"].this):
        return False
    if any(is_volatile(clause) for clause in tree.iter_expressions() if clause.arg_key != "expressions"):
        return False
    sums = []
    for field in tree.expressions:
        target = unalias(field)
        if isinstance(target, exp.Sum) and isinstance(target.this, exp.Rand):
            sums.append(target)
        elif is_volatile(target) or target.find(exp.AggFunc, exp.Window, exp.Query):
            return False
    return bool(sums)


def volatile_cte(tree):
    """One used projection CTE, consumed in full; its evaluated values can be materialized once."""
    with_ = tree.args.get("with_")
    if not with_ or len(with_.expressions) != 1 or with_.args.get("recursive"):
        return False
    cte = with_.expressions[0]
    source = tree.args.get("from_")
    if not (
        only(tree, "with_", "expressions", "from_")
        and source
        and plain_table(source.this)
        and identifier_key(source.this.name) == identifier_key(cte.alias)
        and cte.args.get("materialized") is not False
        and not cte.alias_column_names
        and scalar_projection(cte.this)
        and is_volatile(cte.this)
        and all(isinstance(unalias(f), (exp.Star, exp.Column)) for f in tree.expressions)
    ):
        return False
    if any(isinstance(unalias(f), exp.Star) and not any(unalias(f).args.values()) for f in tree.expressions):
        return True
    # Materializing an unused expression could evaluate a draw or an error
    # that DuckDB prunes from the native CTE.
    used = {identifier_key(unalias(f).name) for f in tree.expressions}
    return all(
        isinstance(unalias(f), exp.Column) or identifier_key(f.alias_or_name) in used
        for f in cte.this.expressions
    )


def supported_field(target):
    if not is_volatile(target):
        return True
    if isinstance(target, (exp.Case, exp.If)):
        arms, _ = branches(target)
        # One byte includes the ELSE arm.
        return len(arms) < 256 and not target.find(exp.Query, exp.AggFunc, exp.Window)
    if draw_comparison(target):
        return True
    return all(type(node) in EAGER_TERMS or volatile_call(node) for node in target.walk())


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
        or any(
            is_volatile(clause)
            for clause in tree.iter_expressions()
            if clause.arg_key not in ("expressions", "order", "where")
        )
        # A draw hoisted below an expanding macro would repeat on every expanded row.
        or has_expanding_macro(tree)
    ):
        return False
    aliases = {identifier_key(table.alias_or_name) for table in tree.find_all(exp.Table)}
    if any(not c.table and identifier_key(c.name) in aliases for c in tree.find_all(exp.Column)):
        # A reference to the complete row must see only its public fields.
        return False
    if any(not isinstance(star.parent, (exp.Select, exp.Column)) for star in tree.find_all(exp.Star)):
        return False
    fields = [unalias(field) for field in tree.expressions]
    if not all(supported_field(f) for f in fields):
        return False
    # A missing occurrence proves rejection by WHERE only if no independent
    # cutoff or join can also discard it.
    where = tree.args.get("where")
    return not (
        where and is_volatile(where) and any(tree.args.get(key) for key in ("joins", "limit", "offset"))
    )


def tagged_branch(value, index, dtype):
    # CASE coerces each value to its common result type. Keep that coercion
    # inside the native arm, including the implicit NULL of a missing ELSE.
    return exp.Struct(
        expressions=[
            exp.PropertyEQ(
                this=exp.to_identifier("cell"), expression=exp.cast(value.copy(), dtype, dialect="duckdb")
            ),
            exp.PropertyEQ(
                this=exp.to_identifier("branch"),
                expression=exp.cast(exp.Literal.number(index), "UTINYINT", dialect="duckdb"),
            ),
        ]
    )


def capture_values(augmented, columns):
    """Project the original draws, or the choice of a volatile WHEN, once."""
    fields = [unalias(field) for field in augmented.expressions[: len(columns)]]
    captures = []
    draws = []
    choices = {}
    tags = []
    # When one field needs a private slot, keep the other volatile fields
    # at that same projection level, in their original order.
    needs_slots = False
    for target in fields:
        if isinstance(target, (exp.Case, exp.If)):
            arms, _ = branches(target)
            needs_slots |= any(is_volatile(p) for p, _ in arms)
        elif is_volatile(target) and not volatile_call(target) and not draw_comparison(target):
            needs_slots = True
    if not needs_slots:
        return augmented, [[None] if volatile_call(f) else [] for f in fields], {}

    for index, target in enumerate(fields):
        names = []
        captures.append(names)
        if not is_volatile(target):
            continue
        if isinstance(target, (exp.Case, exp.If, *COMPARISONS)):
            arms, default = branches(target) if isinstance(target, (exp.Case, exp.If)) else ([], None)
            slot = uid("__dp_choice_")
            if any(is_volatile(predicate) for predicate, _ in arms):
                name = uid("__dp_branch_")
                choices[str(index)] = name
                # Evaluate each predicate and its THEN in native order. Moving
                # every predicate ahead of every THEN changes seeded draws.
                pair = exp.Case(
                    ifs=[
                        exp.If(this=p.copy(), true=tagged_branch(v, i, columns[index]["type"]))
                        for i, (p, v) in enumerate(arms)
                    ],
                    default=tagged_branch(default, len(arms), columns[index]["type"]),
                )
                draws.append(pair.as_(slot))
                target.replace(exp.Dot(this=exp.column(slot), expression=exp.to_identifier("cell")))
                tags.append(exp.Dot(this=exp.column(slot), expression=exp.to_identifier("branch")).as_(name))
            else:
                draws.append(target.copy().as_(slot))
                target.replace(exp.column(slot))
            continue
        for call in list(filter(volatile_call, target.dfs())):
            # Preserve the order of native draws across fields as well
            # as within each expression, including a preceding bare call.
            name = uid("__dp_draw_")
            names.append(None if call is target else name)
            draws.append(call.copy().as_(name, quoted=True))
            call.replace(exp.column(name, quoted=True))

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
    for names in captures:
        for name in filter(None, names):
            augmented.append("expressions", exp.column(name, quoted=True))
    for tag in tags:
        augmented.append("expressions", tag)
    return augmented, captures, choices
