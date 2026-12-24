"""SQL that agents write on published datasets: checked by DuckDB's own parser, run in a sealed worker.

Two barriers:

- the worker opens the copies of the datasets that the query names and the account can read, and
  nothing else: no other file, no network, no connection, no extension;
- the query is one SELECT that names only those datasets, and functions that compute values. DuckDB
  describes its own session to any query (`duckdb_databases()` gives the path of a file on the
  server), so relations and functions are allowed by name, never refused by name.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from .reshape import identifier_key
from .sandbox import Database
from .sql_errors import ANSI
from .sql_worker import RESPONSE_TOO_LARGE
from .types import Record
from .util import Problem, qi, uid

# From the start of the worker to the last row.
QUERY_TIMEOUT = 30.0
# Queries running at once on the instance, and how long another one waits for its turn.
MAX_QUERIES = 4
QUEUE_WAIT = 5.0
THREADS = min(4, os.cpu_count() or 1)
RESOURCES = {"threads": THREADS, "memory_limit": "1GiB", "max_temp_directory_size": "2GiB"}
# What the whole process may allocate: DuckDB's limit leaves out the text of a result.
MEMORY_CEILING = 2 * 1024**3
RESPONSE_LIMIT = 16 * 1024**2
MAX_ERROR_LENGTH = 2000

SELECT_ONLY = (
    "Send one SELECT query on published datasets. Other statements, such as COPY, ATTACH, SET, PRAGMA, "
    "INSTALL or CREATE, are not available. A PIVOT must list its values: PIVOT ... ON column IN ('a', 'b')."
)
# What a query is made of, in DuckDB's serialized syntax tree. A new kind of relation stays refused
# until someone adds it here: SHOW_REF, for example, describes the session.
QUERY_PARTS = frozenset(
    """
    SELECT_NODE SET_OPERATION_NODE RECURSIVE_CTE_NODE
    BASE_TABLE JOIN SUBQUERY TABLE_FUNCTION EXPRESSION_LIST EMPTY PIVOT
    ORDER_MODIFIER LIMIT_MODIFIER LIMIT_PERCENT_MODIFIER DISTINCT_MODIFIER
    ORDER_DEFAULT ASCENDING DESCENDING
    """.split()  # noqa: SIM905
)
# Functions that make rows from their arguments alone.
TABLE_FUNCTIONS = frozenset({"generate_series", "json_each", "json_tree", "range", "unnest"})
# Functions and operators that compute a value from their arguments. Left out: those that read the
# session, its settings, its catalog or the server, write logs, wait, or run SQL given as text.
FUNCTIONS = frozenset(
    """
    != !~ !~~ !~~* !__postfix % & && * ** + - -> ->> / // < <-> << <= <=> <@ = == > >= >> @ @> ^ ^@ | || ~ ~~ ~~*
    ~~~
    abs acos acosh add age aggregate ago any_value apply approx_count_distinct approx_quantile
    approx_top_k arbitrary arg_max arg_max_null arg_max_nulls_last arg_min arg_min_null
    arg_min_nulls_last argmax argmin array_agg array_aggr array_aggregate array_append array_apply
    array_cat array_concat array_contains array_cosine_distance array_cosine_similarity
    array_cross_product array_distance array_distinct array_dot_product array_extract array_filter
    array_grade_up array_has array_has_all array_has_any array_indexof array_inner_product
    array_intersect array_length array_negative_dot_product array_negative_inner_product
    array_pop_back array_pop_front array_position array_prepend array_push_back array_push_front
    array_reduce array_resize array_reverse array_reverse_sort array_select array_slice array_sort
    array_to_json array_to_string array_transform array_unique array_value array_where array_zip ascii
    asin asinh atan atan2 atanh avg bar base64 bin binom bit_and bit_count bit_length bit_or
    bit_position bit_xor bitstring bitstring_agg bool_and bool_or cardinality cbrt ceil ceiling century
    char_length character_length chr concat concat_ws contains corr cos cosh cot count count_if
    count_star countif covar_pop covar_samp cume_dist current_date current_localtime
    current_localtimestamp damerau_levenshtein date_add date_diff date_part date_sub date_trunc datediff
    datepart datesub datetrunc day dayname dayofmonth dayofweek dayofyear days_in_month decade
    decimal_average decimal_division decode degrees dense_rank divide editdist3 element_at encode
    ends_with entropy enum_code enum_first enum_last enum_range enum_range_boundary epoch epoch_ms
    epoch_ns epoch_us equi_width_bins era even exp factorial favg fdiv fill filter first first_value
    flatten floor fmod format format_bytes formatreadabledecimalsize formatreadablesize from_base64
    from_binary from_hex from_json from_json_strict fsum gamma gcd gen_random_uuid generate_series
    geomean geometric_mean get_bit get_current_time get_current_timestamp grade_up greatest
    greatest_common_divisor group_concat hamming hash hex histogram histogram_exact hour if ilike_escape
    instr isfinite isinf isnan isodow isoyear jaccard jaro_similarity jaro_winkler_similarity json
    json_array json_array_length json_contains json_deep_merge json_exists json_extract
    json_extract_path json_extract_path_text json_extract_string json_group_array json_group_object
    json_group_structure json_insert json_keys json_merge_patch json_merge_patch_diff json_normalize
    json_object json_pretty json_quote json_remove json_replace json_set json_strip_nulls json_structure
    json_transform json_transform_strict json_type json_valid json_value julian kahan_sum kurtosis
    kurtosis_pop lag last last_day last_value lcase lcm lead least least_common_multiple left
    left_grapheme len length length_grapheme levenshtein lgamma like_escape list list_aggr list_aggregate
    list_any_value list_append list_apply list_approx_count_distinct list_avg list_bit_and list_bit_or
    list_bit_xor list_bool_and list_bool_or list_cat list_concat list_contains list_cosine_distance
    list_cosine_similarity list_count list_distance list_distinct list_dot_product list_element
    list_entropy list_extract list_filter list_first list_grade_up list_has list_has_all list_has_any
    list_histogram list_indexof list_inner_product list_intersect list_kurtosis list_kurtosis_pop
    list_last list_mad list_max list_median list_min list_mode list_negative_dot_product
    list_negative_inner_product list_pack list_position list_prepend list_product list_reduce list_resize
    list_reverse list_reverse_sort list_select list_sem list_skewness list_slice list_sort list_stddev_pop
    list_stddev_samp list_string_agg list_sum list_transform list_unique list_value list_var_pop
    list_var_samp list_where list_zip listagg ln log log10 log2 lower lpad ltrim lttb mad make_date
    make_time make_timestamp make_timestamp_ms make_timestamp_ns make_timestamptz map map_concat
    map_contains map_contains_entry map_contains_value map_entries map_extract map_extract_value
    map_from_entries map_keys map_values max max_by md5 md5_number mean median microsecond millennium
    millisecond min min_by minute mismatches mod mode month monthname multiply nanosecond nextafter
    nfc_normalize not_ilike_escape not_like_escape now nth_value ntile nullif octet_length ord overlay
    parse_formatted_bytes percent_rank pg_typeof pi position pow power prefix printf product quantile
    quantile_cont quantile_disc quarter radians random range rank rank_dense reduce regexp_escape
    regexp_extract regexp_extract_all regexp_full_match regexp_matches regexp_replace
    regexp_split_to_array regexp_split_to_table regr_avgx regr_avgy regr_count regr_intercept regr_r2
    regr_slope regr_sxx regr_sxy regr_syy repeat replace reservoir_quantile reverse right right_grapheme
    round round_even roundbankers row row_number row_to_json rpad rtrim second sem set_bit sha1 sha256
    sign signbit sin sinh skewness split split_part sqrt st_asgeojson st_astext starts_with stddev
    stddev_pop stddev_samp str_split str_split_regex strftime string_agg string_split string_split_regex
    string_to_array strip_accents strlen strpos strptime struct_concat struct_contains struct_extract
    struct_extract_at struct_has struct_indexof struct_insert struct_keys struct_pack struct_position
    struct_update struct_values substr substring substring_grapheme subtract suffix sum sumkahan switch
    tan tanh text time_bucket timezone timezone_hour timezone_minute to_base to_base64 to_binary
    to_centuries to_days to_decades to_hex to_hours to_json to_microseconds to_millennia to_milliseconds
    to_minutes to_months to_quarters to_seconds to_timestamp to_weeks to_years today
    transaction_timestamp translate trim trunc try_strptime typeof ucase unbin unhex unicode union_extract
    union_tag union_value unnest unpivot_list upper url_decode url_encode uuid uuid_extract_timestamp
    uuid_extract_version uuidv4 uuidv7 var_pop var_samp variance variant_array_length variant_contains
    variant_exists variant_extract variant_extract_string variant_keys variant_type variant_typeof wavg
    week weekday weekofyear weighted_avg xor year yearweek
    """.split()  # noqa: SIM905
)


@dataclass(frozen=True)
class Source:
    """A dataset that a query can name: the file of its copy, and the columns readers get."""

    dataset: str
    copy: str
    path: Path
    # The select list giving the public names, over the only table of the copy.
    projection: str
    table: str


@dataclass(frozen=True)
class Answer:
    # The datasets the query reads, in the order it names them.
    datasets: list[str]
    # `(name, type)` of each column of the result.
    columns: list[tuple[str, str]]
    rows: list[tuple[Any, ...]]


class UnknownRelation(Exception):
    """A name that is neither an open dataset nor a common table expression in scope."""


class _Check:
    """Walks DuckDB's syntax tree of a query, where only allowed relations and functions may appear."""

    def __init__(self, datasets: Iterable[str]) -> None:
        self.datasets = set(datasets)
        self.read: dict[str, None] = {}

    def visit(self, value: Any, scope: frozenset[str]) -> None:
        if isinstance(value, list):
            for item in value:
                self.visit(item, scope)
        elif isinstance(value, dict):
            self._part(value, scope)

    def _part(self, part: Record, scope: frozenset[str]) -> None:
        kind, rest = part.get("type"), dict(part)
        # Expressions have a class; the type of a constant or of a cast is not a string.
        if (
            isinstance(kind, str)
            and "class" not in part
            and kind not in QUERY_PARTS
            and not kind.endswith("_TYPE_INFO")
        ):
            if kind == "SHOW_REF":
                raise refused("Use describe_dataset instead of DESCRIBE, SUMMARIZE and SHOW.")
            raise refused(f"This SQL uses {kind}, which is not available on published datasets.")
        if kind == "BASE_TABLE":
            self._relation(part, scope)
        elif kind == "TABLE_FUNCTION":
            # Whatever the call holds besides its name is visited: its arguments can be whole queries.
            function = dict(rest.pop("function"))
            self._function(function.pop("function_name"), TABLE_FUNCTIONS)
            self.visit(list(function.values()), scope)
        elif "function_name" in part:
            self._function(part["function_name"], FUNCTIONS)
        if "cte_map" in part:
            # Each expression sees those before it; only the recursive half of one sees itself.
            for entry in rest.pop("cte_map")["map"]:
                self.visit(entry["value"], scope)
                scope |= {identifier_key(entry["key"])}
        if kind == "RECURSIVE_CTE_NODE":
            self.visit(rest.pop("right"), scope | {identifier_key(part["cte_name"])})
        self.visit(list(rest.values()), scope)

    def _relation(self, table: Record, scope: frozenset[str]) -> None:
        # As DuckDB compares names: a wider rule would let one name stand for another.
        name = identifier_key(table["table_name"])
        if table.get("schema_name") or table.get("catalog_name"):
            raise refused("Name a dataset by its identifier alone, without a schema or a database.")
        if name in scope:
            return
        if name not in self.datasets:
            raise UnknownRelation(table["table_name"])
        self.read[name] = None

    @staticmethod
    def _function(name: Any, allowed: frozenset[str]) -> None:
        function = identifier_key(str(name))
        if function in allowed:
            return
        message = f"The function {str(name)[:100]} is unknown or not available on published datasets."
        if close := difflib.get_close_matches(function, allowed, 3, 0.75):
            message += f" Similar functions: {', '.join(close)}."
        raise refused(message)


def refused(message: str, code: str = "sql_refused", **detail: Any) -> Problem:
    return Problem(message, 422, {"code": code, **detail})


def check(serialized: str, datasets: Iterable[str]) -> list[str]:
    """The datasets that a query reads, once it is known to be one SELECT reading nothing else.

    `serialized` is what `json_serialize_sql` answers: the tree of the parser that runs the query,
    so that both read the same text the same way.
    """
    walk = _Check(datasets)
    try:
        tree = json.loads(serialized)
        if tree["error"]:
            if tree.get("error_type") != "parser":
                raise refused(SELECT_ONLY)
            position = tree.get("position")
            at = int(position) if str(position).isdigit() else None
            raise refused(f"Parser Error: {tree['error_message']}", "sql_error", position=at)
        if len(tree["statements"]) != 1:
            raise refused(SELECT_ONLY)
        walk.visit(tree["statements"][0]["node"], frozenset())
    except RecursionError:
        raise refused("This query is nested too deeply. Split it into common table expressions.") from None
    return list(walk.read)


class SealedQueries:
    """Runs each query in a worker of its own, started for it and stopped with it."""

    def __init__(self, directory: Path, *, isolated: bool) -> None:
        self.directory, self.isolated = directory, isolated
        self.slots = threading.BoundedSemaphore(MAX_QUERIES)
        self.guard = threading.Lock()
        # What stops each running query, and whether the instance stops: no other one starts then.
        self.running: set[Callable[[], None]] = set()
        self.closed = False

    def close(self) -> None:
        """Stop the running queries, which end with an error."""
        with self.guard:
            self.closed = True
            running = list(self.running)
        for stop in running:
            stop()

    def run(self, sql: str, sources: list[Source], limit: int) -> Answer:
        """The first `limit` rows of a query on these sources, whose files stay until this returns."""
        if not self.slots.acquire(timeout=QUEUE_WAIT):
            raise Problem("Other catalog queries are running. Try again in a moment.", 429)
        temporary = self.directory / uid("query_")
        try:
            temporary.mkdir(mode=0o700, parents=True)
            return self._run(sql, sources, limit, temporary)
        finally:
            self.slots.release()
            shutil.rmtree(temporary, ignore_errors=True)

    def _run(self, sql: str, sources: list[Source], limit: int, temporary: Path) -> Answer:
        expired, database = threading.Event(), None

        def expire() -> None:
            expired.set()
            if database is not None:
                database.stop_worker()

        timer = threading.Timer(QUERY_TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        try:
            with self.guard:
                self.running.add(expire)
                if self.closed:
                    expired.set()
            database = Database(self._policy(sources, temporary), canceled=expired)
            if expired.is_set():
                raise timed_out()
            cursor = database.cursor()
            row = cursor.execute("SELECT json_serialize_sql($1)", [sql]).fetchone()
            assert row is not None
            datasets = check(row[0], (source.dataset for source in sources))
            for source in sources:
                cursor.execute(
                    f"CREATE VIEW {qi(source.dataset)} AS SELECT {source.projection} "
                    f"FROM {qi(source.copy)}.main.{qi(source.table)}"
                )
            cursor.execute(sql)
            columns = [(column[0], column[1]) for column in cursor.description or []]
            # DuckDB computes rows as they are read: a long result stops here.
            return Answer(datasets, columns, cursor.fetchmany(limit))
        except (duckdb.Error, Problem) as error:
            if expired.is_set():
                raise timed_out() from None
            if isinstance(error, Problem):
                raise
            raise self._explained(error, database, sources, temporary) from None
        finally:
            timer.cancel()
            with self.guard:
                self.running.discard(expire)
            if database is not None:
                with suppress(Problem, OSError):
                    database.close()

    def _policy(self, sources: list[Source], temporary: Path) -> Record:
        return {
            "isolated": self.isolated,
            "sealed": True,
            "databases": {source.copy: str(source.path) for source in sources},
            # An empty directory: this worker finds no extension to load.
            "extensions": str(temporary),
            "read_paths": [str(source.path) for source in sources],
            "write_paths": [str(temporary)],
            "temporary": str(temporary),
            "remote_paths": [],
            "resources": RESOURCES,
            "memory_ceiling": MEMORY_CEILING,
            "response_limit": RESPONSE_LIMIT,
        }

    @staticmethod
    def _explained(
        error: duckdb.Error, database: Database | None, sources: list[Source], temporary: Path
    ) -> Problem:
        """What the agent can act on, without a path of the server."""
        text = ANSI.sub("", str(error))
        if text == RESPONSE_TOO_LARGE:
            return refused(
                "The result is too large. Select fewer columns, or shorten long texts, for example with "
                "left(column, 200).",
                "query_too_large",
            )
        if isinstance(error, duckdb.OutOfMemoryException) or database is None or database.closed:
            return refused(
                f"The query needs more than the {RESOURCES['memory_limit']} of memory it may use. Filter "
                "rows earlier, select fewer columns or aggregate.",
                "query_out_of_memory",
            )
        for path in [temporary, *(source.path for source in sources)]:
            text = text.replace(str(path), "the server")
        return refused(re.sub(r"\n{2,}", "\n", text)[:MAX_ERROR_LENGTH], "sql_error")


def timed_out() -> Problem:
    return refused(
        f"The query took more than {QUERY_TIMEOUT:g} seconds and was stopped. Filter rows earlier, "
        "aggregate, or join on the columns that identify a row.",
        "query_timeout",
    )
