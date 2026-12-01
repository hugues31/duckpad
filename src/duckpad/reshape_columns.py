"""Resolve a DuckDB reshape against the ordered public columns of its input."""

from dataclasses import dataclass
from functools import lru_cache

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
    category: exp.Expression
    buckets: list
    measures: list


@dataclass
class UnpivotColumns:
    retained: list
    label: str
    value: str
    entries: dict
    include_nulls: bool


def expand_columns(entry, columns):
    selector = entry.this
    if isinstance(selector, exp.Star) and only(selector, "except_"):
        omitted = {identifier_key(c.name) for c in selector.args.get("except_") or []}
        return [n for n in columns if identifier_key(n) not in omitted]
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
        if len(values) != 1:
            raise UnsupportedReshape("This UNPIVOT has multiple value fields.")
        expanded = []
        for entry in entries:
            if isinstance(entry, exp.Columns):
                expanded.extend(exp.column(n, quoted=True) for n in expand_columns(entry, columns))
            else:
                expanded.append(entry)
        mapping, used = {}, set()
        for entry in expanded:
            value = unalias(entry)
            refs = columns_in(value)
            if len(refs) != 1 or value.find(exp.Query, exp.AggFunc) or is_volatile(value):
                raise UnsupportedReshape("The source column of this UNPIVOT expression is ambiguous.")
            column = names[identifier_key(refs[0])]
            name = entry.alias or column
            if name in mapping:
                raise UnsupportedReshape("Several UNPIVOT entries emit the same label.")
            mapping[name] = value
            used.add(column)
        return UnpivotColumns(
            [n for n in columns if n not in used],
            label,
            values[0].name,
            mapping,
            bool(operation.args.get("include_nulls")),
        )
    if len(fields) != 1:
        raise UnsupportedReshape("This PIVOT combines several category axes.")
    field = fields[0]
    category, buckets = (field.this, field.expressions) if isinstance(field, exp.In) else (field, [])
    if simple and buckets and not isinstance(category, CATEGORY_TERMS):
        raise UnsupportedReshape(
            "DuckDB reads this PIVOT ON expression and its IN list as one true/false category. "
            "Put the category expression in parentheses to trace it."
        )
    if any(not isinstance(unalias(v), (exp.Literal, exp.Null, exp.Boolean, exp.Neg)) for v in buckets):
        raise UnsupportedReshape("The PIVOT categories have no captured labels.")
    measures = (
        (operation.args.get("using") or [exp.Count(this=exp.Star())]) if simple else operation.expressions
    )
    for measure in measures:
        agg = unalias(measure)
        if not isinstance(agg, (exp.Sum, exp.Count, exp.Min, exp.Max, exp.Avg, exp.First)) or not only(
            agg, "this", "big_int"
        ):
            raise UnsupportedReshape("This PIVOT measure has no exact cell mapping.")
        if agg.find(exp.Distinct, exp.Query, exp.Window) or is_volatile(agg):
            raise UnsupportedReshape("This PIVOT measure cannot be replayed exactly.")
    consumed = {identifier_key(n) for e in [category, *measures] for n in columns_in(e)}
    groups = [n for n in columns if identifier_key(n) not in consumed]
    if group := operation.args.get("group"):
        if not all(simple_column(e) for e in group.expressions):
            raise UnsupportedReshape("This PIVOT grouping expression has no captured key.")
        groups = [names[identifier_key(e.name)] for e in group.expressions]
    return PivotColumns(groups, category, buckets, measures)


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
