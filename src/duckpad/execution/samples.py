"""Samples of retained results: validated filters, sorts and seeded random rows, read on a
bounded cursor that never changes what runs compute."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from .. import variables
from ..datasets import Context, Dataset
from ..native import Cursor as NativeCursor
from ..templates import VARIABLE_REFERENCE, bind_variables, check_variables, variable_placeholders
from ..types import Record, SQLCursor
from ..util import Problem, qi, uid
from ..value_types import INTEGER, base_type
from ..views import DIRECTIONS, MAX_FILTER_LENGTH, MAX_SAMPLE_ROWS, MAX_SEED, METHODS
from .contexts import ReaderCursor, interrupt, settle

# Samples, statistics and failing rows stop after this many seconds.
READ_TIMEOUT = 30.0
# Lineage requests stop after this many seconds. A trace runs statements for each step and can
# materialize an intermediate relation, so it gets as long as an assistant turn.
LINEAGE_TIMEOUT = 120.0
# Scalar functions that read settings, the environment or other relations instead of the dataset.
DENIED_FUNCTIONS = {
    "current_setting",
    "getenv",
    "getvariable",
    "which_secret",
    "query",
    "query_table",
    "read_text",
    "read_blob",
}
SEARCH = "duckpad_search"


@dataclass(frozen=True)
class TextShape:
    """What the VARCHAR text of a type can contain.

    A lowercased part of such a text fully matches `parts` or is part of one of `words`.
    `lowercase` texts hold no uppercase letter, so lower() leaves them unchanged.
    """

    parts: re.Pattern[str]
    words: tuple[str, ...] = ()
    lowercase: bool = True

    def may_contain(self, lowered: str) -> bool:
        return bool(self.parts.fullmatch(lowered)) or any(lowered in word for word in self.words)


def text_parts(parts: str, *words: str, lowercase: bool = True) -> TextShape:
    return TextShape(re.compile(parts), words, lowercase)


# Checked against DuckDB's casts by tests/test_results_panel.py; other types are always searched.
# A part of `-1.5e-07` starts anywhere, but a digit is never followed by `-` or `+`.
FLOAT_PARTS = text_parts(r"[+-]?[0-9]*(\.[0-9]*)?(e[+-]?[0-9]*)?", "-inf", "-nan")
TIMESTAMP_PARTS = text_parts(r"[0-9\-:.() bc]*", "-infinity", lowercase=False)
TEXT_SHAPES = {
    "BOOLEAN": text_parts("", "true", "false"),
    "FLOAT": FLOAT_PARTS,
    "DOUBLE": FLOAT_PARTS,
    # `0044-03-15 (BC)`: the era is uppercase.
    "DATE": text_parts(r"[0-9\-() bc]*", "-infinity", lowercase=False),
    **dict.fromkeys(("TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP_NS"), TIMESTAMP_PARTS),
    "TIME": text_parts(r"[0-9:.]*"),
    "UUID": text_parts(r"[0-9a-f\-]*"),
}
INTEGER_PARTS = text_parts(r"-?[0-9]*")
DECIMAL_PARTS = text_parts(r"-?[0-9]*(\.[0-9]*)?")
DECIMAL = re.compile(r"DECIMAL\(\d+,\s*\d+\)")


def text_shape(type_name: str) -> TextShape | None:
    if INTEGER.fullmatch(type_name):
        return INTEGER_PARTS
    if DECIMAL.fullmatch(type_name):
        return DECIMAL_PARTS
    return TEXT_SHAPES.get(type_name)


def search_condition(columns: Iterable[tuple[str, str]], text: str, parameter: str) -> str:
    """SQL that holds when the text of one of the columns contains `text`, ignoring case.

    `columns` pairs SQL expressions with their DuckDB types. Converting values to text is what a
    search costs, so a column whose type never prints `text` (letters in a number column) is not
    read. Only ASCII text is checked this way: DuckDB lowercases a few other letters to ASCII.
    """
    lowered = text.lower() if text.isascii() else None
    terms = []
    for expression, type_name in columns:
        shape = text_shape(type_name)
        if shape and lowered is not None and not shape.may_contain(lowered):
            continue
        value = f"CAST({expression} AS VARCHAR)"
        terms.append(
            f"contains({value if shape and shape.lowercase else f'lower({value})'}, lower({parameter}))"
        )
    return "(" + " OR ".join(terms) + ")" if terms else "false"


def column_types(cursor: SQLCursor, dataset: Dataset) -> dict[str, str]:
    """Public column -> DuckDB type, as the retained relation stores it."""
    return {
        str(name): str(type_name)
        for name, type_name, *_ in cursor.execute(
            f"DESCRIBE SELECT {public_columns(dataset)} FROM {qi(dataset.relation)}"
        ).fetchall()
    }


def public_columns(dataset: Dataset) -> str:
    """The projection naming the stored columns of a retained result after its public columns."""
    return ", ".join(f"{qi(dataset.stored(c['name']))} AS {qi(c['name'])}" for c in dataset.columns)


@dataclass
class Sample:
    """What a sample shows: which rows, how many, in which order. It never changes a result."""

    method: str = "first"
    rows: int | None = None
    seed: int = 0
    filter: str = ""
    search: str = ""
    # `[column, "asc" | "desc"]` pairs, checked against the dataset by `sample_order`.
    order: list[Any] = field(default_factory=list)


def sample_order(value: object, columns: Iterable[str]) -> list[tuple[str, str]]:
    """A list of `[column, "asc" | "desc"]` pairs on existing columns."""
    names = set(columns)
    if not isinstance(value, list):
        raise Problem("The sample order must be a list of columns and directions")
    order: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, list | tuple)
            or len(item) != 2
            or not all(isinstance(part, str) for part in item)
            or item[1] not in DIRECTIONS
        ):
            raise Problem("Sort each column asc or desc")
        if item[0] not in names:
            raise Problem(f"Unknown sort column: {item[0]}")
        order.append((str(item[0]), str(item[1])))
    if len({column for column, _ in order}) != len(order):
        raise Problem("Sort each column once")
    return order


def check_sample(method: str, rows: int | None, seed: int) -> None:
    if method not in METHODS:
        raise Problem("Sample rows are the first rows or a random sample")
    if rows is not None and not 1 <= rows <= MAX_SAMPLE_ROWS:
        raise Problem(f"A sample has between 1 and {MAX_SAMPLE_ROWS:,} rows")
    if not 0 <= seed < MAX_SEED:
        raise Problem("The random seed must be a positive integer")


def sample_condition(
    text: str, columns: Iterable[str], bundle: Record | None, environment: str, computed: Record | None = None
) -> tuple[str, Record, set[str]]:
    """A sample filter validated like a Filter condition, with its variables bound, never pasted.

    Returns the SQL condition, parameter bindings and referenced public column names.
    It is one SQL expression on the dataset's columns: no query, statement, table or parameter.
    `{{ var.name }}` references become named parameters holding the environment's typed value.
    """
    text = text.strip()
    if not text:
        return "", {}, set()
    if len(text) > MAX_FILTER_LENGTH:
        raise Problem("The sample filter is too long")
    check_variables("The sample filter", text)
    names = {column.casefold(): column for column in columns}
    referenced: set[str] = set()
    try:
        parsed = sqlglot.parse(VARIABLE_REFERENCE.sub("NULL", text), read="duckdb")
    except sqlglot.errors.SqlglotError as error:
        raise Problem(f"Invalid sample filter: {text}") from error
    if len(parsed) != 1 or parsed[0] is None:
        raise Problem("The sample filter must be one SQL condition, written without WHERE")
    tree = parsed[0]
    forbidden = (exp.Query, exp.DDL, exp.DML, exp.Command, exp.Table, exp.Placeholder, exp.Parameter)
    if isinstance(tree, forbidden) or any(tree.find_all(*forbidden)):
        raise Problem("The sample filter must be one SQL condition on this output's columns, without a query")
    bound = {
        part.name.casefold()
        for function in tree.find_all(exp.Lambda)
        for part in function.expressions
        if isinstance(part, exp.Identifier | exp.Column)
    }
    for column in tree.find_all(exp.Column):
        first = column.parts[0].name if column.parts else column.name
        if first.casefold() in names:
            referenced.add(names[first.casefold()])
        elif first.casefold() not in bound:
            raise Problem(f"Unknown column in the sample filter: {column.sql(dialect='duckdb')}")
    for function in tree.find_all(exp.Anonymous, exp.Func):
        name = function.name if isinstance(function, exp.Anonymous) else function.sql_name()
        if name.casefold() in DENIED_FUNCTIONS:
            raise Problem(f"The sample filter cannot call {name}")
    values = variable_values(VARIABLE_REFERENCE.findall(text), bundle, environment, computed)
    placeholders = variable_placeholders(values, {SEARCH: None})
    substituted = bind_variables("The sample filter", text, values, placeholders)
    try:
        sql = sqlglot.parse_one(substituted, read="duckdb").sql(dialect="duckdb")
    except sqlglot.errors.SqlglotError as error:
        raise Problem(f"Invalid sample filter: {text}") from error
    return sql, {placeholders[name]: value["value"] for name, value in values.items()}, referenced


def variable_values(
    names: Iterable[str], bundle: Record | None, environment: str, computed: Record | None = None
) -> Record:
    """Name -> type and value of the project variables a sample filter references."""
    names = list(dict.fromkeys(names))
    if not names:
        return {}
    declared, file_error = variables.inspect_declarations(bundle or {})
    values = {}
    for name in names:
        if name not in declared:
            raise Problem(
                file_error or f"The sample filter references variable {name}, which is not declared"
            )
        variable = declared[name]
        if base_type(variable["type"]) not in variables.EXPRESSION_TYPES:
            raise Problem(f"Variable {name} has a {variable['type']} value, which a condition cannot use")
        value = variables.resolve(variable, environment, (computed or {}).get(name))
        if "error" in value:
            raise Problem(f"Variable {name}: {value['error']}")
        values[name] = {"type": variable["type"], "value": value["value"]}
    return values


def row_alias(columns: Iterable[str]) -> str:
    """A name for the row identity that no public column uses."""
    taken = {column.casefold() for column in columns}
    alias = "__duckpad_row"
    while alias in taken:
        alias += "_"
    return alias


def retained_rows(dataset: Dataset, row: str) -> str:
    """The public columns of a retained result, with each row's identity named `row`."""
    return f"SELECT rowid AS {qi(row)}, {public_columns(dataset)} FROM {qi(dataset.relation)}"


def sample_query(
    dataset: Dataset, sample: Sample, condition: str, types: dict[str, str] | None = None
) -> tuple[str, str, str]:
    """The relations of a sample: (common table expressions, row identity, sample row order).

    Rows keep their identity in the retained relation, so lineage can explain any of them.
    A search reads the column `types` from `column_types`; without them it reads every column.
    """
    columns = [c["name"] for c in dataset.columns]
    row = row_alias(columns)
    where = []
    if condition:
        where.append(f"({condition})")
    if sample.search:
        typed = [(qi(c), (types or {}).get(c, "")) for c in columns]
        where.append(search_condition(typed, sample.search, f"${SEARCH}"))
    order = ", ".join(f"{qi(column)} {direction.upper()}" for column, direction in sample.order)
    ordering = f"{order}, {qi(row)}" if order else qi(row)
    if sample.rows is None:
        chosen = "SELECT * FROM matched"
    elif sample.method == "random":
        chosen = f"SELECT * FROM matched USING SAMPLE reservoir({int(sample.rows)} ROWS) REPEATABLE ({int(sample.seed)})"
    else:
        chosen = f"SELECT * FROM matched ORDER BY {ordering} LIMIT {int(sample.rows)}"
    common = (
        f"WITH base AS ({retained_rows(dataset, row)}), "
        f"matched AS (SELECT * FROM base{' WHERE ' + ' AND '.join(where) if where else ''}), "
        f"chosen AS ({chosen}) "
    )
    return common, row, ordering


def sample_bindings(sample: Sample, condition_bindings: Record) -> Record:
    bindings = dict(condition_bindings)
    if sample.search:
        bindings[SEARCH] = sample.search
    return bindings


@contextmanager
def reading(
    context: Context,
    datasets: Iterable[Dataset],
    timeout: float | None = None,
    *,
    canceled: threading.Event | None = None,
    nodes: Iterable[str] = (),
    resolve: Callable[[SQLCursor], Iterable[Dataset]] | None = None,
) -> Generator[SQLCursor, None, None]:
    """A cursor that reads retained results outside the context lock.

    It is registered like a lineage reader, so a run waits for it before dropping the results,
    interrupts it first, and it stops after `timeout` seconds.

    A lineage request passes the event that stops it, the other nodes whose recalculation stops
    it too, and may `resolve` the results it reads under the registering lock.
    """
    datasets = list(datasets)
    display = canceled is None
    settle(context)
    database = context.db
    assert database is not None
    cursor = database.cursor()
    if canceled is not None:
        cursor = ReaderCursor(cursor, canceled)
    elif isinstance(cursor, duckdb.DuckDBPyConnection):
        cursor = NativeCursor(cursor)
    request = uid("read_")
    canceled, expired = canceled or threading.Event(), threading.Event()

    def expire() -> None:
        expired.set()
        canceled.set()
        interrupt(cursor)

    timeout = READ_TIMEOUT if timeout is None else timeout
    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    try:
        with context.lock:
            # A run that changed connection settings may have moved the results to a new worker.
            current = context.db is database and context.moved.is_set()
            if current and resolve is not None:
                datasets = [*datasets, *resolve(cursor)]
            if not current or any(context.datasets.get(dataset.id) is not dataset for dataset in datasets):
                raise Problem("This result was replaced. Reload it.", 409)
            context.lineage[request] = {
                "cursor": cursor,
                "canceled": canceled,
                "nodes": {dataset.node for dataset in datasets} | set(nodes),
                "display": display,
            }
        timer.start()
        yield cursor
    except Exception as error:
        if expired.is_set():
            raise Problem(
                f"Reading this result took more than {timeout:g} seconds and was stopped.", 422
            ) from error
        # A lineage request that a recalculation stopped already explains it.
        if canceled.is_set() and not (isinstance(error, Problem) and error.status == 409):
            raise Problem("This result was replaced while it was read. Reload it.", 409) from error
        raise
    finally:
        timer.cancel()
        with context.lock:
            context.lineage.pop(request, None)
        with suppress(duckdb.Error, Problem):
            cursor.close()


@contextmanager
def lineage_request(
    context: Context,
    resolve: Callable[[SQLCursor], Iterable[Dataset]],
    canceled: threading.Event | None = None,
    nodes: Iterable[str] = (),
) -> Generator[SQLCursor, None, None]:
    """A lineage request's cursor, stopped by `canceled` or by a recalculation of what it reads.

    `resolve` lists those results under the lock that registers the request. Unlike a display
    reader, it stops as soon as they turn stale, and its cursor starts no statement once stopped.
    """
    with reading(
        context,
        (),
        LINEAGE_TIMEOUT,
        canceled=canceled or threading.Event(),
        nodes=nodes,
        resolve=resolve,
    ) as cursor:
        yield cursor
