"""Resolve a DuckDB reshape against the ordered public columns of its input."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import product

import duckdb
from sqlglot import exp

from .reshape import identifier_key, only, plain_table, simple_column, simple_relation
from .sqlast import is_volatile, sql
from .util import qi


class UnsupportedReshape(ValueError):
    """The input cells or the generated column layout cannot be identified exactly."""


# DuckDB binds `ON <term> IN (...)` as a category and its labels only for these
# terms. `ON k - 5 IN (...)` is a single true/false category.
CATEGORY_TERMS = (exp.Column, exp.Func, exp.Paren)


def unalias(expression):
    return expression.this if isinstance(expression, (exp.Alias, exp.PivotAlias)) else expression


def direct_input(source):
    """The palette uses a projection to choose the implicit grouping columns."""
    if (
        isinstance(source, exp.Table)
        and isinstance(source.this, exp.Identifier)
        and simple_relation(source, "pivots")
    ):
        return source, None
    if isinstance(source, exp.Subquery) and simple_relation(source, "pivots"):
        query = source.this
        if (
            isinstance(query, exp.Select)
            and only(query, "from_", "expressions")
            and query.args.get("from_")
            and plain_table(query.args["from_"].this)
            and all(simple_column(e) for e in query.expressions)
        ):
            return query.args["from_"].this, [e.name for e in query.expressions]
    raise UnsupportedReshape("This reshape needs a captured intermediate input.")


def columns_in(expression):
    return list(dict.fromkeys(c.name for c in expression.find_all(exp.Column)))


@dataclass
class PivotColumns:
    groups: list
    axes: list
    measures: list

    def discover(self, cursor, table, bindings):
        """Read dynamic axis domains in DuckDB's native label order from the immutable input."""
        domains = []
        for term, buckets in self.axes:
            labels = []
            if not buckets:
                category = sql(term)
                labels = [
                    r[0]
                    for r in cursor.execute(
                        f"SELECT DISTINCT CAST({category} AS VARCHAR) AS label FROM {qi(table)} "
                        f"WHERE ({category}) IS NOT NULL ORDER BY label",
                        {p.name: bindings[p.name] for p in term.find_all(exp.Placeholder)},
                    ).fetchall()
                ]
            domains.append(labels)
        return domains

    def labels(self, captured=None):
        """Expand the native Cartesian layout, preserving labels even when their names collide."""
        captured = captured or []
        choices = [
            buckets or [exp.Literal.string(v) for v in labels]
            for (_, buckets), labels in zip(self.axes, captured or [[] for _ in self.axes], strict=True)
        ]
        return list(product(*choices))


@dataclass
class UnpivotColumns:
    retained: list
    label: str
    values: list
    entries: list
    include_nulls: bool


def expand_columns(entry, columns):
    selector = entry.this
    if isinstance(selector, exp.Star) and only(selector, "except_"):
        omitted = {identifier_key(c.name) for c in selector.args.get("except_") or []}
        return [n for n in columns if identifier_key(n) not in omitted]
    # Name lists are case-insensitive identifiers. The strings tested by a
    # lambda are case-sensitive values. Both forms retain input schema order.
    if isinstance(selector, exp.Array) and all(v.is_string for v in selector.expressions):
        names = {identifier_key(v.this) for v in selector.expressions}
        if names and names <= {identifier_key(n) for n in columns}:
            return [n for n in columns if identifier_key(n) in names]
    if isinstance(selector, exp.Lambda) and isinstance(selector.this, exp.In):
        predicate = selector.this
        if selector.expressions == [predicate.this] and all(v.is_string for v in predicate.expressions):
            names = {v.this for v in predicate.expressions}
            if selected := [n for n in columns if n in names]:
                return selected
    # Let the native binder expand RE2 patterns, name lists and name predicates
    # over empty columns. The selector can only refer to names and literals.
    expressions = (
        exp.Literal,
        exp.Array,
        exp.Lambda,
        exp.Identifier,
        exp.StartsWith,
        exp.EndsWith,
        exp.RegexpLike,
        exp.Like,
        exp.Lower,
        exp.Upper,
        exp.And,
        exp.Or,
        exp.Not,
        exp.EQ,
        exp.NEQ,
        exp.In,
    )
    if not all(isinstance(node, expressions) for node in selector.walk()):
        raise UnsupportedReshape("This COLUMNS selector has no captured column expansion.")
    return list(bind_columns(sql(entry), tuple(columns)))


@lru_cache(maxsize=256)
def bind_columns(selector, columns):
    # Opening a database costs tens of milliseconds; runs, traces and static
    # analysis resolve the same selector against the same schema repeatedly.
    fields = ", ".join(f"NULL AS {qi(n)}" for n in columns)
    try:
        with duckdb.connect(config={"enable_external_access": "false", "threads": "1"}) as db:
            return tuple(
                r[0] for r in db.execute(f"DESCRIBE SELECT {selector} FROM (SELECT {fields})").fetchall()
            )
    except duckdb.Error as error:
        raise UnsupportedReshape("This COLUMNS selector could not be bound to the input schema.") from error


def layout(operation, columns):
    if operation.alias_column_names:
        raise UnsupportedReshape("Renamed reshape output lists have no captured column mapping.")
    names = {identifier_key(n): n for n in columns}
    simple = operation.this is not None
    fields = operation.expressions if simple else operation.args["fields"]
    if operation.args.get("unpivot"):
        if simple:
            into = operation.args.get("into")
            values = into.expressions if into else [exp.column("value")]
            label, entries = into.this.name if into else "name", fields
        else:
            if len(fields) != 1 or operation.args.get("value_columns_first"):
                raise UnsupportedReshape("This UNPIVOT has multiple name or value fields.")
            values, label, entries = operation.expressions, fields[0].this.name, fields[0].expressions
        if len(values) == 1 and isinstance(values[0], exp.Tuple):
            values = values[0].expressions
        expanded = []
        for entry in entries:
            if isinstance(entry, exp.Columns):
                expanded.extend(exp.column(n, quoted=True) for n in expand_columns(entry, columns))
            else:
                expanded.append(entry)
        mapping, used = [], set()
        for entry in expanded:
            value = unalias(entry)
            terms = value.expressions if isinstance(value, exp.Tuple) else [value]
            labels = []
            if len(terms) != len(values):
                raise UnsupportedReshape("The UNPIVOT entry width differs from its value columns.")
            for term in terms:
                refs = columns_in(term)
                if len(refs) != 1 or term.find(exp.Query, exp.AggFunc) or is_volatile(term):
                    raise UnsupportedReshape("The source column of this UNPIVOT expression is ambiguous.")
                column = names[identifier_key(refs[0])]
                labels.append(column)
                used.add(column)
            mapping.append((entry.alias or "_".join(labels), terms))
        return UnpivotColumns(
            [n for n in columns if n not in used],
            label,
            [v.name for v in values],
            mapping,
            bool(operation.args.get("include_nulls")),
        )
    axes = []
    for field in fields:
        category, buckets = (field.this, field.expressions) if isinstance(field, exp.In) else (field, [])
        if simple and buckets and not isinstance(category, CATEGORY_TERMS):
            raise UnsupportedReshape(
                "DuckDB reads this PIVOT ON expression and its IN list as one true/false category. "
                "Put the category expression in parentheses to trace it."
            )
        if any(not isinstance(unalias(v), (exp.Literal, exp.Null, exp.Boolean, exp.Neg)) for v in buckets):
            raise UnsupportedReshape("The PIVOT categories have no captured labels.")
        axes.append((category, buckets))
    measures = (
        (operation.args.get("using") or [exp.Count(this=exp.Star())]) if simple else operation.expressions
    )
    for measure in measures:
        agg = unalias(measure)
        if not isinstance(agg, exp.AggFunc):
            raise UnsupportedReshape("This PIVOT measure has no exact cell mapping.")
        if agg.find(exp.Distinct, exp.Query, exp.Window) or is_volatile(agg):
            raise UnsupportedReshape("This PIVOT measure cannot be replayed exactly.")
    consumed = {identifier_key(n) for e in [*(c for c, _ in axes), *measures] for n in columns_in(e)}
    groups = [n for n in columns if identifier_key(n) not in consumed]
    if group := operation.args.get("group"):
        if not all(simple_column(e) for e in group.expressions):
            raise UnsupportedReshape("This PIVOT grouping expression has no captured key.")
        groups = [names[identifier_key(e.name)] for e in group.expressions]
    return PivotColumns(groups, axes, measures)


def resolve_layout(shape, datasets):
    source, operation = shape
    table, selected = direct_input(source)
    if table.name not in datasets:
        raise UnsupportedReshape("This reshape needs a captured intermediate input.")
    data = datasets[table.name]
    names = {identifier_key(c["name"]): c["name"] for c in data.columns}
    columns = [names[identifier_key(n)] for n in selected] if selected is not None else list(names.values())
    if len(set(columns)) != len(columns):
        raise UnsupportedReshape("The reshape input has ambiguous projected column names.")
    return data, layout(operation, columns)
