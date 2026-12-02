"""DuckDB grouping expressions and aggregate calls used by materialization and lineage."""

from functools import partial
from typing import ClassVar

import sqlglot
from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.tokens import TokenType

# DuckDB applies DISTINCT to the entire argument tuple. SQLGlot's cross-dialect
# aggregate builders can fold it into a single nullable struct or reject it.
PAIRED = {
    "corr",
    "covar_pop",
    "covar_samp",
    "regr_avgx",
    "regr_avgy",
    "regr_count",
    "regr_intercept",
    "regr_r2",
    "regr_slope",
    "regr_sxx",
    "regr_sxy",
    "regr_syy",
    "weighted_avg",
    "wavg",
}
NATIVE = PAIRED | {
    "arbitrary",
    "bitstring_agg",
    "decimal_average",
    "entropy",
    "favg",
    "fsum",
    "geomean",
    "geometric_mean",
    "histogram",
    "histogram_exact",
    "kahan_sum",
    "kurtosis_pop",
    "mad",
    "product",
    "sumkahan",
    "reservoir_quantile",
    "arg_min_null",
    "arg_max_null",
    "arg_min_nulls_last",
    "arg_max_nulls_last",
    "lttb",
    "approx_top_k",
}


PIVOT_MODIFIERS = {TokenType.ORDER_BY, TokenType.LIMIT, TokenType.OFFSET}
PIVOT_QUERY_ARGS = {"expressions", "from_", "order", "limit", "offset"}


def native_aggregate(name, args):
    if args and isinstance(args[0], exp.Distinct):
        first, *rest = args[0].expressions
        args = [exp.Distinct(expressions=[first]), *rest, *args[1:]]
    return exp.AnonymousAggFunc(this=name, expressions=args)


class LineageDuckDB(DuckDB):
    class Parser(DuckDB.Parser):
        FUNCTIONS: ClassVar = {
            **DuckDB.Parser.FUNCTIONS,
            **{name.upper(): partial(native_aggregate, name) for name in NATIVE},
        }

        def _parse_simplified_pivot(self, is_unpivot=None):
            # DuckDB sorts and pages a simplified PIVOT or UNPIVOT with trailing ORDER BY,
            # LIMIT and OFFSET clauses. Read them as the same query over the reshaped result.
            pivot = super()._parse_simplified_pivot(is_unpivot=is_unpivot)
            if not self._match_set(PIVOT_MODIFIERS, advance=False):
                return pivot
            query = self._parse_query_modifiers(exp.select("*").from_(exp.Subquery(this=pivot)))
            if any(value for key, value in query.args.items() if key not in PIVOT_QUERY_ARGS):
                self.raise_error("A PIVOT or UNPIVOT statement accepts only ORDER BY, LIMIT and OFFSET")
            return query

    class Generator(DuckDB.Generator):
        def withingroup_sql(self, expression):
            # DuckDB accepts these ordered-set forms directly. Keep direction,
            # null ordering and fraction lists intact when compiling the node.
            names = {
                exp.Mode: "MODE",
                exp.PercentileCont: "PERCENTILE_CONT",
                exp.PercentileDisc: "PERCENTILE_DISC",
            }
            if name := names.get(type(expression.this)):
                args = self.sql(expression.this, "this")
                return f"{name}({args}) WITHIN GROUP ({self.sql(expression.expression).strip()})"
            return super().withingroup_sql(expression)


def parse_query(query):
    tree = sqlglot.parse_one(query, read=LineageDuckDB)
    limit = tree.args.get("limit")
    if limit and isinstance(limit.expression, exp.Subquery):
        scalar = limit.expression.this
        if (
            isinstance(scalar, exp.Select)
            and all(k == "expressions" or not v for k, v in scalar.args.items())
            and len(scalar.expressions) == 1
            and isinstance(scalar.expressions[0], exp.Literal)
            and scalar.expressions[0].is_int
        ):
            limit.set("expression", scalar.expressions[0].copy())
    return tree


def selection_key(aggregate):
    """The ranking argument of arg_min/arg_max supplies selection context."""
    if isinstance(aggregate, (exp.ArgMin, exp.ArgMax)):
        return aggregate.expression
    if isinstance(aggregate, exp.AnonymousAggFunc) and aggregate.name.lower() in {
        "arg_min_null",
        "arg_max_null",
        "arg_min_nulls_last",
        "arg_max_nulls_last",
    }:
        return aggregate.expressions[1]
    return None


def grouping_terms(node):
    """Visit grouping items without descending into scalar key expressions."""
    if isinstance(node, (exp.Group, exp.GroupingSets, exp.Rollup, exp.Cube, exp.Tuple)):
        for child in node.expressions:
            yield from grouping_terms(child)
    elif isinstance(node, exp.Paren):
        yield from grouping_terms(node.this)
    else:
        yield node


def grouping_keys(group):
    if not group:
        return []
    if not group.find(exp.GroupingSets, exp.Rollup, exp.Cube):
        return group.expressions.copy()
    keys = []
    for term in grouping_terms(group):
        if (
            isinstance(term, exp.Literal)
            and term.is_int
            and 1 <= int(term.this) <= len(group.parent.expressions)
        ):
            key = group.parent.expressions[int(term.this) - 1]
            term = key.this if isinstance(key, exp.Alias) else key
        keys.append(term)
    return list(dict.fromkeys(keys))


def grouping_mask(keys):
    return exp.GroupingId(expressions=[k.copy() for k in keys])


def mask_bit(size, index):
    return 1 << (size - index - 1)
