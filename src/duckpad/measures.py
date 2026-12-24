"""Measures of a published dataset: checking an aggregate formula, and the query that computes some.

A formula is one aggregate expression on the columns of its dataset. DuckDB's own parser reads it,
so that the check and the query understand the same text the same way. The query keeps the formula
as written: other columns that it reads take names that no formula can mistake for one of its own.
"""

from __future__ import annotations

import datetime
import difflib
import json
import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache, lru_cache
from typing import Any

import duckdb

from .catalog_sql import FUNCTIONS
from .execution.results import NUMERIC_TYPES, TEMPORAL_TYPES
from .reshape import identifier_key
from .semantics import MAX_FORMULA_LENGTH, NAME
from .types import Record
from .util import Problem, literal, qi

# The parts of an expression a formula may hold. A class of a later DuckDB stays refused until
# someone adds it here.
EXPRESSIONS = frozenset(
    """
    BETWEEN CASE CAST COLLATE COLUMN_REF COMPARISON CONJUNCTION CONSTANT FUNCTION LAMBDA OPERATOR TYPE
    """.split()  # noqa: SIM905
)
CONSTRUCTS = {
    "SUBQUERY": "a subquery",
    "WINDOW": "a window function",
    "PARAMETER": "a parameter",
    "STAR": "* outside COUNT(*)",
    "POSITIONAL_REFERENCE": "a column position",
}
# Values that DuckDB reads without parentheses, like columns, when no column has their name.
SESSION_VALUES = frozenset(
    {"current_date", "current_time", "current_timestamp", "localtime", "localtimestamp"}
)
BEFORE, AFTER = "SELECT (\n", "\n)"
PERIODS = ("day", "week", "month", "quarter", "year")
OPERATORS = {"=": "=", "!=": "<>", "<": "<", "<=": "<=", ">": ">", ">=": ">="}
FILTERS = (*OPERATORS, "in", "not_in", "contains", "is_null", "is_not_null")
MAX_FILTER_VALUES = 1_000
INTEGERS = re.compile(r"U?(TINYINT|SMALLINT|INTEGER|BIGINT)")
DECIMAL = re.compile(r"DECIMAL\((\d+),(\d+)\)")
TEXTS = re.compile(r"VARCHAR|ENUM\(.*\)", re.DOTALL)
PLAIN = re.compile(r"[a-z_][a-z0-9_]*")


# Reading a formula


@cache
def _parser() -> duckdb.DuckDBPyConnection:
    """A connection that only parses and describes: it opens no file, extension or connection."""
    return duckdb.connect(
        config={
            "enable_external_access": False,
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
            "threads": 1,
            "memory_limit": "256MB",
        }
    )


_starting = threading.Lock()


def _cursor() -> duckdb.DuckDBPyConnection:
    with _starting:
        return _parser().cursor()


@cache
def aggregates() -> frozenset[str]:
    """The names of DuckDB's aggregate functions."""
    rows = _cursor().execute(
        "SELECT DISTINCT function_name FROM duckdb_functions() WHERE function_type = 'aggregate'"
    )
    return frozenset(name for (name,) in rows.fetchall())


@dataclass(frozen=True)
class Reference:
    """A name that a formula reads: a column, then the fields of a structure."""

    path: tuple[str, ...]
    aggregated: bool


@lru_cache(maxsize=4096)
def _read(formula: str) -> tuple[tuple[Reference, ...], Problem | None]:
    try:
        return tuple(_references(formula)), None
    except Problem as error:
        return (), error


def references(formula: str) -> tuple[Reference, ...]:
    """The names an aggregate formula reads, or a Problem telling why it is not one."""
    found, error = _read(formula)
    if error is not None:
        raise Problem(str(error), error.status, error.detail)
    return found


def _references(formula: str) -> list[Reference]:
    if not formula.strip():
        raise Problem("Write a formula, such as SUM(amount)", 422, {"code": "formula_not_aggregate"})
    if len(formula) > MAX_FORMULA_LENGTH:
        raise Problem(
            f"A formula has at most {MAX_FORMULA_LENGTH:,} characters", 422, {"code": "formula_refused"}
        )
    # On its own line, so that a comment ending the formula hides nothing after it.
    row = _cursor().execute("SELECT json_serialize_sql($1)", [BEFORE + formula + AFTER]).fetchone()
    assert row is not None
    try:
        tree = json.loads(row[0])
        if tree["error"]:
            raise Problem(
                f"DuckDB cannot read this formula: {tree['error_message']}", 422, {"code": "formula_refused"}
            )
        statements = tree["statements"]
        node = statements[0]["node"]
        if (
            len(statements) != 1
            or node["type"] != "SELECT_NODE"
            or len(node["select_list"]) != 1
            or node["from_table"]["type"] != "EMPTY"
            or node["modifiers"]
            or node["cte_map"]["map"]
            or any(node.get(clause) for clause in ("where_clause", "group_expressions", "having", "qualify"))
        ):
            raise Problem(
                "A formula is one aggregate expression, such as SUM(amount), without any other part of a query",
                422,
                {"code": "formula_construct"},
            )
        walk = _Formula()
        walk.visit(node["select_list"][0], frozenset(), False)
    except RecursionError:
        raise Problem("This formula is nested too deeply", 422, {"code": "formula_refused"}) from None
    if not walk.aggregate:
        raise Problem(
            "A measure sums up rows: use an aggregate, such as SUM(amount) or COUNT(*)",
            422,
            {"code": "formula_not_aggregate"},
        )
    return walk.references


class _Formula:
    """Walks DuckDB's syntax tree of an expression, where only what computes on columns may appear."""

    def __init__(self) -> None:
        self.references: list[Reference] = []
        self.aggregate = False

    def visit(self, value: Any, local: frozenset[str], aggregated: bool) -> None:
        if isinstance(value, list):
            for item in value:
                self.visit(item, local, aggregated)
        elif isinstance(value, dict):
            self._part(value, local, aggregated)

    def _part(self, part: Record, local: frozenset[str], aggregated: bool) -> None:
        kind = part.get("class")
        if kind is not None and (kind not in EXPRESSIONS or part.get("type") == "GROUPING_FUNCTION"):
            construct = CONSTRUCTS.get(kind, str(part.get("type")))
            raise Problem(
                f"A formula computes on the columns of its dataset alone: remove {construct}",
                422,
                {"code": "formula_construct"},
            )
        if kind == "COLUMN_REF":
            path = tuple(part["column_names"])
            if identifier_key(path[0]) not in local:
                self.references.append(Reference(path, aggregated))
            return
        if kind == "CONSTANT":
            return
        # DuckDB reads `document -> '$.price'` as a lambda too, but only `lambda x: …` names a parameter.
        if kind == "LAMBDA" and part["syntax_type"] != "SINGLE_ARROW":
            names = _parameters(part["lhs"])
            self.visit(part["expr"], local | names, aggregated)
            return
        if kind == "FUNCTION":
            name = identifier_key(part["function_name"])
            if name not in FUNCTIONS or name == "unnest" or part.get("schema") or part.get("catalog"):
                message = (
                    f"The function {part['function_name'][:100]} is unknown or not available in a measure."
                )
                if close := difflib.get_close_matches(name, FUNCTIONS - {name, "unnest"}, 3, 0.75):
                    message += f" Similar functions: {', '.join(close)}."
                raise Problem(
                    message, 422, {"code": "formula_function", "function": part["function_name"][:100]}
                )
            if name in aggregates():
                self.aggregate = aggregated = True
        self.visit([value for key, value in part.items() if key != "class"], local, aggregated)


def _parameters(part: Any) -> frozenset[str]:
    """The names that a lambda function gives to its values."""
    if isinstance(part, list):
        return frozenset().union(*map(_parameters, part))
    if not isinstance(part, dict):
        return frozenset()
    if part.get("class") == "COLUMN_REF":
        return frozenset({identifier_key(part["column_names"][-1])})
    return frozenset().union(*map(_parameters, part.values()))


def columns_read(formula: str, columns: Iterable[str], excluded: Iterable[str] = ()) -> list[str]:
    """The columns of a dataset that a formula reads, or a Problem about the first one it lacks.

    `excluded` are columns of the output that its readers do not get, told apart only for the
    people who can see them.
    """
    known = {identifier_key(name): name for name in columns}
    hidden = {identifier_key(name): name for name in excluded}
    found: dict[str, None] = {}
    for reference in references(formula):
        key = identifier_key(reference.path[0])
        if key not in known:
            if key in hidden:
                raise Problem(
                    f"The catalog does not show the column {hidden[key]}: show it, or change the formula",
                    422,
                    {"code": "formula_excluded_column", "column": hidden[key]},
                )
            if len(reference.path) == 1 and key in SESSION_VALUES:
                continue
            raise Problem(
                f"The dataset has no column {reference.path[0]}",
                422,
                {"code": "formula_unknown_column", "column": reference.path[0]},
            )
        if not reference.aggregated:
            raise Problem(
                f"Use the column {known[key]} inside an aggregate, such as MAX({known[key]})",
                422,
                {"code": "formula_bare_column", "column": known[key]},
            )
        found[known[key]] = None
    return list(found)


def value_type(formula: str, types: Mapping[str, str]) -> str | None:
    """The type of a checked formula on columns of these types; None when a type is unknown here."""
    used = columns_read(formula, types)
    fields = ", ".join(f"CAST(NULL AS {types[name]}) AS {qi(name)}" for name in used) or "1 AS one"
    cursor = _cursor()
    try:
        cursor.execute(f"DESCRIBE SELECT {fields}")
    except duckdb.Error:
        # A type from an extension, which only the workers load.
        return None
    try:
        row = cursor.execute(
            f"DESCRIBE {BEFORE}{formula}{AFTER} FROM (SELECT {fields}) GROUP BY ()"
        ).fetchone()
    except duckdb.Error as error:
        cause = str(error).split("\n\n")[0].strip()
        raise Problem(f"DuckDB refuses this formula: {cause}", 422, {"code": "formula_refused"}) from None
    assert row is not None
    return str(row[1])


# Joining datasets


def comparable(left: str, right: str) -> bool:
    """Whether values of both types are compared as they are.

    A conversion could make two distinct keys equal, and match a row with several others.
    """
    if left == right:
        return True

    def whole(name: str) -> bool:
        decimal = DECIMAL.fullmatch(name)
        return bool(INTEGERS.fullmatch(name) or (decimal and decimal[2] == "0" and int(decimal[1]) <= 18))

    if whole(left) and whole(right):
        return True
    decimals = DECIMAL.fullmatch(left), DECIMAL.fullmatch(right)
    if decimals[0] and decimals[1]:
        return decimals[0][2] == decimals[1][2]
    return bool(TEXTS.fullmatch(left) and TEXTS.fullmatch(right))


def identifier(name: str) -> str:
    """A name in SQL, quoted only when it needs it."""
    return name if PLAIN.fullmatch(name) and name not in _reserved() else qi(name)


@cache
def _reserved() -> frozenset[str]:
    rows = _cursor().execute(
        "SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category <> 'unreserved'"
    )
    return frozenset(name for (name,) in rows.fetchall())


def unused(name: str, taken: Iterable[str]) -> str:
    """A name that differs from the others, whatever their case."""
    names = {identifier_key(other) for other in taken}
    while identifier_key(name) in names:
        name += "_"
    return name


@dataclass(frozen=True)
class Relation:
    """A dataset as a query reads it: its identifier, and the readable columns with their types."""

    dataset: str
    types: Mapping[str, str]


@dataclass(frozen=True)
class Join:
    """A relationship: columns of the dataset, each with the column of `target` that it matches."""

    name: str
    target: Relation
    columns: Mapping[str, str]


@dataclass(frozen=True)
class Field:
    """A column that a request names, of the dataset or of a dataset it joins."""

    # As the request writes it: `region`, or `customers.segment`.
    label: str
    column: str
    type: str
    join: str | None = None


@dataclass
class Request:
    """What to compute, once every name is known: `measures` are `(name, formula)` pairs."""

    base: Relation
    measures: list[tuple[str, str]]
    # Fields to group by, each with the period its dates are cut into, if any.
    groups: list[tuple[Field, str | None]] = field(default_factory=list)
    filters: list[tuple[Field, str, Any]] = field(default_factory=list)
    period: tuple[Field, datetime.date | None, datetime.date | None] | None = None
    order: list[tuple[str, str]] = field(default_factory=list)
    joins: dict[str, Join] = field(default_factory=dict)


def group_label(column: Field, period: str | None) -> str:
    return f"{column.label}:{period}" if period else column.label


def value(item: Any, column: Field) -> str:
    """A filter's value as SQL of its column."""
    if item is None:
        raise Problem(f"Filter {column.label} with is_null or is_not_null instead of a null value", 422)
    if isinstance(item, (list, dict)):
        raise Problem(f"Filter {column.label} with one text, number, or true or false", 422)
    if TEXTS.fullmatch(column.type) and not isinstance(item, str):
        # Comparing texts with a number would convert every text of the column.
        return literal(json.dumps(item))
    return literal(item)


def condition(expression: str, column: Field, operator: str, operand: Any) -> str:
    if operator in OPERATORS:
        return f"{expression} {OPERATORS[operator]} {value(operand, column)}"
    if operator in ("is_null", "is_not_null"):
        return f"{expression} IS {'NOT ' if operator == 'is_not_null' else ''}NULL"
    if operator in ("in", "not_in"):
        if not isinstance(operand, list) or not 1 <= len(operand) <= MAX_FILTER_VALUES:
            raise Problem(f"Filter {column.label} with a list of 1 to {MAX_FILTER_VALUES:,} values", 422)
        values = ", ".join(value(item, column) for item in operand)
        return f"{expression} {'NOT ' if operator == 'not_in' else ''}IN ({values})"
    if operator == "contains":
        if not isinstance(operand, str) or not operand:
            raise Problem(f"Filter {column.label} with the text that its values contain", 422)
        folded = "strip_accents(lower({}))"
        text = folded.format(f"CAST({expression} AS VARCHAR)")
        return f"contains({text}, {folded.format(literal(operand))})"
    raise Problem(f"Unknown filter {operator!r}. Use one of: {', '.join(FILTERS)}", 422)


def measure_query(request: Request) -> str:
    """One SELECT computing measures. Each row of the dataset counts once, matched or not.

    The caller has checked every formula, and that no joined dataset repeats a key.
    """
    base, known = request.base, list(request.base.types)
    alias = unused(base.dataset, known)
    aliases: dict[str, str] = {}
    for name in request.joins:
        aliases[name] = unused(name, [*known, alias, *aliases.values()])
    fields = [column for column, _ in request.groups] + [column for column, _, _ in request.filters]
    fields += [request.period[0]] if request.period else []
    renamed: dict[tuple[str, str], str] = {}
    joins = []
    for name, join in request.joins.items():
        read = [*join.columns.values(), *(f.column for f in fields if f.join == name)]
        for column in dict.fromkeys(read):
            renamed[name, column] = unused(f"{name}.{column}", [*known, *renamed.values()])
        selected = ", ".join(
            f"{identifier(column)} AS {identifier(renamed[name, column])}" for column in dict.fromkeys(read)
        )
        matched = " AND ".join(
            f"{identifier(alias)}.{identifier(own)} = "
            f"{identifier(aliases[name])}.{identifier(renamed[name, other])}"
            for own, other in join.columns.items()
        )
        joins.append(
            f"LEFT JOIN (SELECT {selected} FROM {identifier(join.target.dataset)}) "
            f"AS {identifier(aliases[name])}\n  ON {matched}"
        )

    def expression(column: Field) -> str:
        if column.join is None:
            return f"{identifier(alias)}.{identifier(column.column)}"
        return f"{identifier(aliases[column.join])}.{identifier(renamed[column.join, column.column])}"

    selected, positions = [], {}
    for column, period in request.groups:
        label = group_label(column, period)
        read_column = expression(column)
        if period:
            read_column = f"CAST(date_trunc('{period}', {read_column}) AS DATE)"
        selected.append(f"{read_column} AS {identifier(label)}")
        positions.setdefault(label, len(selected))
    for name, formula in request.measures:
        text = formula.strip()
        # A comment that ends the formula must end with its line.
        text = f"({text}\n)" if "--" in text or "\n" in text else f"({text})"
        selected.append(f"{text} AS {identifier(name)}")
        positions[name] = len(selected)
    conditions = [condition(expression(column), column, *rest) for column, *rest in request.filters]
    if request.period:
        column, start, end = request.period
        if start:
            conditions.append(f"{expression(column)} >= DATE '{start.isoformat()}'")
        # An end on the last day of the calendar, as in "until 9999-12-31", bounds nothing.
        if end and end < datetime.date.max:
            # The whole last day counts, also for a column that holds times.
            after = end + datetime.timedelta(days=1)
            conditions.append(f"{expression(column)} < DATE '{after.isoformat()}'")
    grouped = range(1, len(request.groups) + 1)
    order = [
        f"{positions[name]}{' DESC' if direction == 'desc' else ''} NULLS LAST"
        for name, direction in request.order
    ]
    order += [
        str(position) for position in grouped if position not in {positions[n] for n, _ in request.order}
    ]
    source = identifier(base.dataset) + (f" AS {identifier(alias)}" if alias != base.dataset else "")
    lines = ["SELECT\n  " + ",\n  ".join(selected), f"FROM {source}", *joins]
    if conditions:
        lines.append("WHERE " + "\n  AND ".join(conditions))
    if request.groups:
        lines.append("GROUP BY " + ", ".join(map(str, grouped)))
    if order:
        lines.append("ORDER BY " + ", ".join(order))
    return "\n".join(lines)


def measurable(type_name: str) -> bool:
    return NUMERIC_TYPES.fullmatch(type_name) is not None


def temporal(type_name: str) -> bool:
    return TEMPORAL_TYPES.fullmatch(type_name) is not None


def valid_name(name: str) -> bool:
    return NAME.fullmatch(name) is not None
