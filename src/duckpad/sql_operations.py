"""Stable names of the SQL operations that lineage responses report, translated from SQLGlot.

Responses never expose a SQLGlot class key: an upgrade renaming or splitting a class must
fail the vocabulary tests instead of silently changing a name that clients read. Every
name is the DuckDB function a user writes, in lower case. Aliases collapse onto the
function DuckDB documents them as: `group_concat` and `listagg` report `string_agg`,
`array_agg` reports `list`, `max_by` reports `arg_max`.
"""

from sqlglot import exp

from .sql_groups import NATIVE

# An aggregate function that the table below does not name.
UNNAMED_AGGREGATE = "aggregate"

AGGREGATES: dict[type[exp.Expression], str] = {
    exp.AnyValue: "any_value",
    exp.ApproxDistinct: "approx_count_distinct",
    exp.ApproxQuantile: "approx_quantile",
    exp.ArgMax: "arg_max",
    exp.ArgMin: "arg_min",
    exp.ArrayAgg: "list",
    exp.Avg: "avg",
    exp.BitwiseAndAgg: "bit_and",
    exp.BitwiseOrAgg: "bit_or",
    exp.BitwiseXorAgg: "bit_xor",
    exp.Count: "count",
    exp.CountIf: "count_if",
    exp.First: "first",
    exp.GroupConcat: "string_agg",
    exp.Kurtosis: "kurtosis",
    exp.Last: "last",
    exp.LogicalAnd: "bool_and",
    exp.LogicalOr: "bool_or",
    exp.Max: "max",
    exp.Median: "median",
    exp.Min: "min",
    exp.Mode: "mode",
    exp.PercentileCont: "quantile_cont",
    exp.PercentileDisc: "quantile_disc",
    exp.Quantile: "quantile_disc",
    exp.Skewness: "skewness",
    exp.Stddev: "stddev_samp",
    exp.StddevPop: "stddev_pop",
    exp.StddevSamp: "stddev_samp",
    exp.Sum: "sum",
    exp.Variance: "var_samp",
    exp.VariancePop: "var_pop",
}
# The lineage parser keeps these DuckDB aggregates under the name written (see sql_groups.NATIVE).
NATIVE_ALIASES = {
    "arbitrary": "first",
    "fsum": "kahan_sum",
    "sumkahan": "kahan_sum",
    "geometric_mean": "geomean",
    "wavg": "weighted_avg",
}
NATIVE_AGGREGATES = {name: NATIVE_ALIASES.get(name, name) for name in NATIVE}

SET_OPERATIONS: dict[type[exp.Expression], str] = {
    exp.Union: "union",
    exp.Intersect: "intersect",
    exp.Except: "except",
}


def aggregate_function(aggregate: exp.Expression) -> str:
    """The stable name of an aggregate function call, or `aggregate` when it has none."""
    if isinstance(aggregate, exp.AnonymousAggFunc):
        return NATIVE_AGGREGATES.get(aggregate.name.lower(), UNNAMED_AGGREGATE)
    return AGGREGATES.get(type(aggregate), UNNAMED_AGGREGATE)


def aggregate_operation(target: exp.Expression) -> str | None:
    """The stable name of one aggregate call over input columns, or None for another expression.

    The listed contributions of such a call are its operands, so a client can show
    `SUM(amount)` as the sum of the listed values. In `SUM(amount * 2)` they are not.
    Among DISTINCT aggregates, only COUNT(DISTINCT ...) is named, as `count_distinct`.
    """
    aggregate = target.this if isinstance(target, exp.Filter) else target
    if isinstance(aggregate, (exp.IgnoreNulls, exp.RespectNulls)):
        aggregate = aggregate.this
    if isinstance(aggregate, exp.WithinGroup):
        keys = aggregate.expression.expressions if isinstance(aggregate.expression, exp.Order) else []
        argument = keys[0].this if keys else None
        aggregate = aggregate.this
    else:
        argument = next(aggregate.iter_expressions(), None)
    if not isinstance(aggregate, exp.AggFunc):
        return None
    if isinstance(argument, exp.Order):
        argument = argument.this
    # SQLGlot writes BOOL_AND(flag) as BOOL_AND(CAST(flag AS BOOLEAN)), which lineage reads back.
    if isinstance(aggregate, (exp.LogicalAnd, exp.LogicalOr)) and isinstance(argument, exp.Cast):
        argument = argument.this
    if isinstance(argument, exp.Distinct):
        return "count_distinct" if isinstance(aggregate, exp.Count) else None
    if not isinstance(argument, (exp.Column, exp.Star)):
        return None
    return aggregate_function(aggregate)


def set_operation(tree: exp.Expression) -> str:
    """The set operator of a query, lower case: `union`, `intersect` or `except`."""
    return SET_OPERATIONS[type(tree)]
