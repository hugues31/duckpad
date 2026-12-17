"""Unit tests of lineage tracing, one SQL construct visitor at a time, over in-memory DuckDB data."""

from decimal import Decimal

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from duckpad import materialize as materialization
from duckpad.builtin_templates import BUILTINS
from duckpad.datasets import Context, Dataset
from duckpad.lineage import Lineage
from duckpad.materialize import identity_type, narrowest_identity, plan_materialization, publish_view
from duckpad.set_stages import view_identity
from duckpad.templates import compile_template, parse_template
from duckpad.trace import Coverage, TraceQuery
from duckpad.trace import builders as b
from duckpad.util import literal

# Stored rows 0 to 4 hold ids 1 to 5.
SOURCE = (
    "SELECT * FROM (VALUES (1, 'A', 10, 'X'), (2, 'A', 20, 'X'), (3, 'A', 20, 'Y'), "
    "(4, 'B', 30, 'Z'), (5, 'B', 40, 'Z')) t(id, grp, value, category)"
)


def materialize(context, name, query, source=False, bindings=None):
    """Publish a dataset as the engine does, with its row witnesses and group values."""
    dependencies = {
        t.name: context.datasets[t.name]
        for t in sqlglot.parse_one(query, read="duckdb").find_all(exp.Table)
        if t.name in context.datasets
    }
    statement = {"table": name, "sql": query, "bindings": bindings or {}}
    plan = plan_materialization(context.db, statement, dependencies, instrument=not source)
    context.db.execute(plan["sql"], statement["bindings"])
    columns, column_map, _ = publish_view(context.db, name, plan)
    data = Dataset(
        id=name,
        node=name,
        port="result",
        columns=columns,
        count=context.db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0],
        run="run",
        query=query,
        bindings=statement["bindings"],
        dependencies={table: dependency.id for table, dependency in dependencies.items()},
        fingerprint="fingerprint",
        source=source,
        storage=plan["storage"],
        column_map=column_map,
        witnesses=plan["witnesses"],
        groups=plan["groups"],
        volatile_branches=plan.get("volatile_branches", {}),
        volatile_values=plan.get("volatile_values", []),
        append_boundary=plan.get("append_boundary"),
    )
    context.datasets[name] = data
    return data


@pytest.fixture
def context():
    with duckdb.connect() as db:
        context = Context("worktree", "dev", db)
        materialize(context, "src", SOURCE, source=True)
        yield context


class Explanation:
    def __init__(self, tracer, contributions, selection, distinct):
        self.tracer = tracer
        self.records = contributions
        self.contributions = cells(tracer, contributions)
        self.selection = cells(tracer, selection)
        self.distinct = distinct

    def groups(self):
        """Distinct values and their row counts, as lineage pages them."""
        base, value = self.distinct
        query = f"SELECT v, COUNT(*) FROM (SELECT {value} AS v {base}) q WHERE v IS NOT NULL GROUP BY v ORDER BY v"
        return self.tracer.cursor.execute(query).fetchall()


def cells(tracer, query):
    """Contributing cells as (relation, stored row, column); intermediate relations are named by port."""
    if not query:
        return []
    rows = tracer.cursor.execute(
        f"SELECT DISTINCT node, port, row_id, column_name FROM ({query}) c"
    ).fetchall()
    return sorted((node if port == "result" else port, row, column) for node, port, row, column in rows)


@pytest.fixture
def explain(context):
    """Trace one cell of a query over `src`."""

    def run(query, row=0, column=0, **options):
        name = f"step_{len(context.datasets)}"
        data = materialize(context, name, query)
        tracer = TraceQuery(context, context.db.cursor(), data, row)
        return Explanation(tracer, *tracer.trace(tracer.normalize(data), column, **options))

    return run


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        ("SELECT value * 2 FROM src", "projection"),
        ("SELECT id FROM src WHERE value > 15", "filter"),
        ("SELECT a.id FROM src a JOIN src b ON a.id = b.id", "join"),
        ("SELECT DISTINCT grp FROM src", "distinct"),
        ("SELECT grp FROM src GROUP BY grp", "aggregate"),
        ("SELECT SUM(value) FROM src", "aggregate"),
        ("SELECT SUM(value) OVER () FROM src", "window"),
        ("SELECT grp FROM src UNION SELECT category FROM src", "union"),
        ("SELECT grp FROM src INTERSECT SELECT grp FROM src", "intersect"),
        ("SELECT grp FROM src EXCEPT SELECT category FROM src", "except"),
    ],
)
def test_each_construct_has_its_visitor(explain, query, kind):
    assert explain(query).tracer.kind == kind


def test_projection_reads_the_witnessed_row(explain):
    result = explain("SELECT value * 2 AS doubled FROM src ORDER BY id", row=1)
    assert result.tracer.expression == '"src"."value" * 2'
    assert result.contributions == [("src", 1, "value")]
    assert result.selection == []


def test_filter_reports_its_condition_cells_as_context(explain):
    result = explain("SELECT id FROM src WHERE value > 15 ORDER BY id")
    assert result.contributions == [("src", 1, "id")]
    assert result.selection == [("src", 1, "value")]


def test_join_reads_one_row_of_each_side(explain):
    result = explain("SELECT a.id, b.value FROM src a JOIN src b ON b.id = a.id + 1 ORDER BY a.id", column=1)
    assert result.contributions == [("src", 1, "value")]
    assert result.selection == [("src", 0, "id"), ("src", 1, "id")]


def test_distinct_reads_every_equal_occurrence(explain):
    result = explain("SELECT DISTINCT grp FROM src ORDER BY grp")
    assert result.contributions == [("src", 0, "grp"), ("src", 1, "grp"), ("src", 2, "grp")]


def test_rows_without_witnesses_refuse_ambiguous_occurrences(explain):
    with pytest.raises(Coverage, match="indistinguishable duplicate occurrences"):
        explain("WITH t AS (SELECT * FROM src) SELECT grp FROM t ORDER BY grp")


def test_aggregate_reads_its_group(explain):
    result = explain("SELECT grp, SUM(value) AS total FROM src GROUP BY grp ORDER BY grp", row=1, column=1)
    assert result.contributions == [("src", 3, "value"), ("src", 4, "value")]


def test_aggregate_group_without_captured_values_matches_output_rows(explain):
    result = explain(
        "WITH t AS (SELECT * FROM src) SELECT grp, SUM(value) FROM t GROUP BY grp ORDER BY grp",
        row=1,
        column=1,
    )
    assert not result.tracer.dataset.groups
    assert result.contributions == [("t", 3, "value"), ("t", 4, "value")]


def test_extreme_aggregate_reads_its_ties_and_context_reads_the_group(explain):
    query = "SELECT grp, MAX(value) AS top FROM src GROUP BY grp ORDER BY grp"
    assert explain(query, column=1).contributions == [("src", 1, "value"), ("src", 2, "value")]
    context = explain(query, column=1, all_context=True)
    assert context.contributions == [("src", 0, "value"), ("src", 1, "value"), ("src", 2, "value")]


def test_extreme_aggregate_ignores_pagination_of_the_groups(explain):
    result = explain(
        "SELECT grp, MAX(value) AS top FROM src GROUP BY grp ORDER BY grp DESC LIMIT 1 OFFSET 1", column=1
    )
    assert result.contributions == [("src", 1, "value"), ("src", 2, "value")]


def test_aggregate_filter_selects_rows_and_reports_its_condition(explain):
    result = explain("SELECT SUM(value) FILTER (WHERE id > 1) AS total FROM src WHERE grp = 'A'")
    assert result.contributions == [("src", 1, "value"), ("src", 2, "value")]
    assert ("src", 0, "id") in result.selection


def test_aggregate_keeps_alternative_conditions_inside_the_group(explain):
    query = "SELECT grp, SUM(value) FILTER (WHERE id = 1 OR id = 4) FROM src WHERE id < 2 OR id > 3 GROUP BY grp ORDER BY grp"
    assert explain(query, row=0, column=1).contributions == [("src", 0, "value")]
    assert explain(query, row=1, column=1).contributions == [("src", 3, "value")]


def test_count_distinct_groups_values_and_selects_one_value(explain):
    query = "SELECT grp, COUNT(DISTINCT category) AS n FROM src GROUP BY grp ORDER BY grp"
    assert explain(query, column=1).groups() == [("X", 2), ("Y", 1)]
    result = explain(query, column=1, distinct_key='"X"')
    assert result.contributions == [("src", 0, "category"), ("src", 1, "category")]


def test_aggregate_explains_each_extremum_separately(explain):
    result = explain("SELECT MAX(value) - MIN(value) FROM src")
    assert result.contributions == [("src", 0, "value"), ("src", 4, "value")]
    assert len(result.tracer.operands) == 2


def test_independent_windows_keep_their_own_contributions(explain):
    result = explain("SELECT SUM(value) OVER () + MIN(value) OVER () FROM src")
    assert result.contributions == [("src", i, "value") for i in range(5)]
    assert len(result.tracer.operands) == 2


def test_window_reads_its_frame(explain):
    query = "SELECT id, SUM(value) OVER (PARTITION BY grp ORDER BY id ROWS UNBOUNDED PRECEDING) FROM src ORDER BY id"
    assert explain(query, row=1, column=1).contributions == [("src", 0, "value"), ("src", 1, "value")]


def test_navigation_window_reads_one_row(explain):
    result = explain("SELECT id, LAG(value, 1, 0) OVER (ORDER BY id) FROM src ORDER BY id", row=3, column=1)
    assert result.contributions == [("src", 2, "value")]


def test_ranking_window_reads_its_partition_order(explain):
    result = explain(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY id) FROM src ORDER BY id", row=4, column=1
    )
    assert result.contributions == [("src", 3, "id"), ("src", 4, "id")]


def test_extreme_window_reads_its_ties(explain):
    result = explain("SELECT id, MAX(value) OVER (PARTITION BY grp) FROM src ORDER BY id", column=1)
    assert result.contributions == [("src", 1, "value"), ("src", 2, "value")]


def test_window_filter_keeps_alternative_conditions_inside_the_frame(explain):
    query = (
        "SELECT id, SUM(value) FILTER (WHERE id = 1 OR id = 3) OVER (PARTITION BY grp) FROM src ORDER BY id"
    )
    assert explain(query, column=1).contributions == [("src", 0, "value"), ("src", 2, "value")]
    assert explain(query, row=3, column=1).contributions == []


def test_distinct_window_groups_frame_values(explain):
    query = "SELECT id, COUNT(DISTINCT category) OVER (PARTITION BY grp) FROM src ORDER BY id"
    assert explain(query, column=1).groups() == [("X", 2), ("Y", 1)]
    result = explain(query, column=1, distinct_key='"Y"')
    assert result.contributions == [("src", 2, "category")]


def test_joined_window_keeps_independent_source_cells(context, explain):
    materialize(context, "fees", "SELECT * FROM (VALUES (1,2),(2,NULL),(3,4)) t(id,fee)", source=True)
    query = """SELECT a.id, SUM(a.value * b.fee) OVER w AS total,
            LAG(a.value * b.fee IGNORE NULLS) OVER w AS prior
        FROM src a JOIN fees b ON a.id=b.id WINDOW w AS (ORDER BY a.id)
        QUALIFY rank() OVER w = 3"""
    assert context.db.execute(query).fetchall() == [(3, 100, 20)]
    assert explain(query, column=1).contributions == [
        ("fees", 0, "fee"),
        ("fees", 2, "fee"),
        ("src", 0, "value"),
        ("src", 2, "value"),
    ]
    assert explain(query, column=2).contributions == [("fees", 0, "fee"), ("src", 0, "value")]


@pytest.mark.parametrize(
    ("query", "row", "cells"),
    [
        (
            "WITH x AS (SELECT * FROM src WHERE id > 1) SELECT id, sum(value) OVER (ORDER BY id) FROM x ORDER BY id",
            1,
            [("x", 0, "value"), ("x", 1, "value")],
        ),
        (
            "SELECT id, lag(value) OVER (ORDER BY id) FROM (SELECT * FROM src WHERE id > 1) x ORDER BY id",
            1,
            [("x", 0, "value")],
        ),
        (
            "SELECT grp, lag(sum(value)) OVER (ORDER BY grp) FROM src GROUP BY grp ORDER BY grp",
            1,
            [("grouped_window_input", 0, "_dp_group_value_1")],
        ),
    ],
)
def test_uncaptured_window_steps_use_their_unique_occurrence(explain, query, row, cells):
    assert explain(query, row=row, column=1).contributions == cells


def test_uncaptured_window_steps_refuse_duplicate_occurrences(explain):
    query = "WITH x AS (SELECT * FROM src UNION ALL SELECT * FROM src) SELECT id, sum(value) OVER (PARTITION BY id) FROM x"
    with pytest.raises(Coverage, match="Several input occurrences"):
        explain(query, column=1)


def test_navigation_inside_an_expression_replays_a_unique_order(explain):
    query = "SELECT id, value - lag(value) OVER (PARTITION BY grp ORDER BY id) AS delta FROM src ORDER BY id"
    assert explain(query, row=2, column=1).contributions == [("src", 1, "value"), ("src", 2, "value")]
    tied = explain("SELECT value - lag(value) OVER (ORDER BY value) FROM src ORDER BY id", row=2)
    assert ("src", 2, "value") in tied.contributions and len(tied.contributions) == 2


def test_window_member_and_fill_origins(explain):
    assert explain("SELECT STRING_AGG(category, ',') OVER () FROM src").contributions == [
        ("src", i, "category") for i in range(5)
    ]
    assert explain("SELECT fill(value) OVER (ORDER BY id) FROM src ORDER BY id").contributions == [
        ("src", 0, "value")
    ]


@pytest.mark.parametrize("order", ["id", "id DESC"])
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING",
        "ROWS BETWEEN UNBOUNDED PRECEDING AND 2 PRECEDING",
        "ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING",
        "ROWS BETWEEN 2 PRECEDING AND 1 FOLLOWING EXCLUDE CURRENT ROW",
    ],
)
def test_unique_rows_frames_read_the_nearest_rows(context, explain, order, frame):
    window = f"OVER (ORDER BY {order} {frame})"
    query = f"SELECT id, list(id) {window} AS ids, median(value) {window} AS m FROM src ORDER BY id"
    native = context.db.execute(query.replace("FROM src", f"FROM ({SOURCE}) src")).fetchall()
    for row, (_, ids, _) in enumerate(native):
        expected = [("src", i - 1, "id") for i in sorted(ids or [])]
        assert explain(query, row=row, column=1).contributions == expected


def test_continuous_quantile_reads_both_neighbours_of_a_rounded_position(context, explain):
    # DuckDB interpolates at (101 - 1) * 0.07 = 7.000000000000001, between positions 7 and 8.
    materialize(context, "hundred", "SELECT i::DOUBLE AS v FROM range(101) t(i)", source=True)
    result = explain("SELECT quantile_cont(v, 0.07) FROM hundred")
    assert result.contributions == [("hundred", 7, "v"), ("hundred", 8, "v")]


def test_tied_list_order_keeps_every_member(explain):
    # Rows 0 and 1 share category X with different values: their sequence is unknown, not their cells.
    result = explain(
        "SELECT grp, list(value ORDER BY category) AS l FROM src GROUP BY grp ORDER BY grp", column=1
    )
    assert result.contributions == [("src", 0, "value"), ("src", 1, "value"), ("src", 2, "value")]


def test_frame_order_proof_reads_only_the_retained_table(context):
    query = (
        "SELECT s.id, sum(s.value) OVER (ORDER BY u.id ROWS 1 PRECEDING) AS t FROM src s "
        "JOIN (VALUES (1, 0), (2, 0), (3, 1)) u(sid, id) ON u.sid = s.id"
    )
    data = materialize(context, "joined", query)
    assert "unique" not in data.witnesses["s"]["frame_orders"].values()


def test_navigation_argument_order_without_a_witness(explain):
    with pytest.raises(Coverage, match="argument ordering"):
        explain("SELECT lag(value ORDER BY id) OVER () FROM src")


def test_union_matches_equal_rows_on_both_sides(explain):
    result = explain(
        "SELECT category FROM src WHERE id < 3 UNION SELECT category FROM src WHERE id = 2 ORDER BY 1"
    )
    assert result.tracer.expression == "UNION · category"
    assert result.contributions == [
        ("left", 0, "category"),
        ("left", 1, "category"),
        ("right", 0, "category"),
    ]


def test_except_reports_its_right_side_as_context(explain):
    result = explain("SELECT grp FROM src EXCEPT SELECT category FROM src ORDER BY 1")
    assert result.contributions == [("left", 0, "grp"), ("left", 1, "grp"), ("left", 2, "grp")]
    assert len(result.selection) == 5


def test_set_operations_with_all_are_not_covered(explain):
    with pytest.raises(Coverage, match="Set operations with ALL"):
        explain("SELECT grp FROM src UNION ALL SELECT grp FROM src")


def test_ctes_and_derived_tables_become_explainable_relations(explain):
    result = explain(
        "WITH a AS (SELECT * FROM src WHERE grp = 'A') SELECT SUM(value) FROM (SELECT * FROM a) d"
    )
    assert [(alias, data.port) for alias, data in result.tracer.sources.items()] == [("d", "d")]
    assert result.contributions == [("d", 0, "value"), ("d", 1, "value"), ("d", 2, "value")]


def test_grouped_windows_read_their_grouped_stage(explain):
    result = explain(
        "SELECT grp, SUM(SUM(value)) OVER (ORDER BY grp) FROM src GROUP BY grp ORDER BY grp", column=1
    )
    assert [data.port for data in result.tracer.sources.values()] == ["grouped_window_input"]
    assert result.contributions == [("grouped_window_input", 0, "_dp_group_value_1")]


def test_renamed_storage_columns_keep_their_public_name(context, explain):
    materialize(context, "mid", "SELECT id AS rowid, value FROM src")
    result = explain("SELECT rowid, value FROM mid WHERE rowid > 3 ORDER BY rowid")
    assert result.tracer.expression.startswith('"mid"."__dp_user_')
    assert result.contributions == [("mid", 3, "rowid")]


def test_source_columns_named_with_spaces_stand_for_whole_rows(context, explain):
    materialize(
        context, "people", "SELECT * FROM (VALUES ('Ada', 1), ('Bob', 2)) t(\"First Name\", id)", source=True
    )
    result = explain("SELECT COUNT(*) FROM people")
    assert result.contributions == [("people", 0, "First Name"), ("people", 1, "First Name")]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("SELECT id FROM src WHERE random() > 0.1 LIMIT 1", "Volatile expressions"),
        (
            "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT n FROM r",
            "Recursive CTE",
        ),
        ("SELECT DISTINCT a.id FROM src a SEMI JOIN src b ON a.id = b.id", "SEMI/ANTI join"),
    ],
)
def test_steps_without_exact_provenance_are_refused(explain, query, message):
    with pytest.raises(Coverage, match=message):
        explain(query)


def test_assembled_list_traces_the_selected_occurrence(explain):
    query = "SELECT unnest([id, value]) AS v FROM src"
    assert explain(query, row=0).contributions == [("src", 0, "id")]
    assert explain(query, row=1).contributions == [("src", 0, "value")]


def test_description_reads_null_group_keys(context, explain):
    materialize(
        context, "gaps", "SELECT * FROM (VALUES (NULL, 1), ('A', 2), (NULL, 3)) t(grp, value)", source=True
    )
    result = explain("SELECT grp, SUM(value) FROM gaps GROUP BY grp ORDER BY grp NULLS FIRST", column=1)
    response = {"total": 2, "offset": 0, "contributions": []}
    assert result.tracer.describe(response)["selection"] == ["grp IS NULL"]


@pytest.mark.parametrize(
    "value", [None, True, False, 0, -5, 1.5, -1e20, Decimal("10.50"), "it's", b"ab", [1, "a"]]
)
def test_value_literals_render_like_util_literal(value):
    assert b.value(value).sql(dialect="duckdb") == literal(value)


def test_conditions_combine_without_changing_precedence():
    condition = b.every([sqlglot.condition("a OR b"), sqlglot.condition("c")])
    assert condition.sql(dialect="duckdb") == "(a OR b) AND c"
    assert b.every([]).sql() == "TRUE"
    assert b.union_all([]) is None


@pytest.mark.parametrize(
    "query",
    [
        "SELECT id, value * 2 FROM src WHERE grp = 'A' OR id > 4 ORDER BY id",
        "SELECT grp, MAX(value) FILTER (WHERE id > 1) FROM src WHERE id < 5 GROUP BY grp ORDER BY grp",
        "WITH t AS (SELECT * FROM src) SELECT grp, COUNT(DISTINCT category) FROM t GROUP BY grp ORDER BY grp",
        "SELECT id, MIN(value) FILTER (WHERE id > 1) OVER (PARTITION BY grp) FROM src ORDER BY id",
        "SELECT id, COUNT(DISTINCT category) OVER (PARTITION BY grp) FROM src ORDER BY id",
        "SELECT grp FROM src EXCEPT SELECT category FROM src ORDER BY 1",
    ],
)
def test_tracing_leaves_the_normalized_step_unchanged(context, query):
    data = materialize(context, "step", query)
    tracer = TraceQuery(context, context.db.cursor(), data, 0)
    tree = tracer.normalize(data)
    normalized = tree.sql(dialect="duckdb")
    first = tracer.trace(tree, len(tree.selects) - 1)
    tracer.trace(tree, len(tree.selects) - 1, all_context=True)
    if first[2]:
        tracer.trace(tree, len(tree.selects) - 1, distinct_key='"X"')
    assert tree.sql(dialect="duckdb") == normalized
    assert tracer.trace(tree, len(tree.selects) - 1) == first


class Statements:
    """A cursor recording the statements lineage pages execute."""

    def __init__(self, cursor):
        self.cursor, self.executed = cursor, []

    def execute(self, query, parameters=None):
        self.executed.append(query)
        return self.cursor.execute(query, parameters or [])


def page(result, offset=0, size=5):
    """A page as lineage reads it: (row, column) of each record, its total and its statements."""
    cursor = Statements(result.tracer.cursor)
    found = Lineage.page(cursor, result.records, offset, size)
    return [(c["row"], c["column"]) for c in found["contributions"]], found["total"], cursor.executed


@pytest.mark.parametrize(
    ("query", "column", "exact"),
    [
        ("SELECT grp, SUM(value) FROM src GROUP BY grp ORDER BY grp", 1, True),
        ("SELECT grp, SUM(value + id) FROM src WHERE id > 0 GROUP BY grp ORDER BY grp", 1, True),
        ("SELECT id, value * 2 FROM src WHERE value > 5 ORDER BY id", 1, True),
        ("SELECT a.id, a.value + b.id FROM src a JOIN src b ON a.id = b.id ORDER BY a.id", 1, True),
        ("SELECT id, SUM(value) OVER (PARTITION BY grp) FROM src ORDER BY id", 1, True),
        ("SELECT grp FROM src UNION SELECT category FROM src ORDER BY 1", 0, True),
        # A join repeats the rows of one side for each match on the other.
        (
            "SELECT a.grp, SUM(a.value) FROM src a JOIN src b ON a.grp = b.grp GROUP BY a.grp ORDER BY 1",
            1,
            False,
        ),
        # Both sides of a self-join read the same cells.
        ("SELECT a.id, a.value + b.value FROM src a JOIN src b ON a.id = b.id ORDER BY a.id", 1, False),
        ("SELECT SUM(value) - MIN(value) FROM src", 0, False),
    ],
)
def test_records_are_deduplicated_only_when_a_cell_can_repeat(explain, query, column, exact):
    result = explain(query, column=column)
    assert result.records.exact is exact
    records, total, statements = page(result, size=100)
    # Whatever the proof, a page never shows or counts a cell twice.
    assert len(records) == len(set(records)) == total == len(result.contributions)
    assert any("SELECT DISTINCT" in statement for statement in statements) is not exact


def test_joined_rows_and_shared_cells_are_counted_once(explain):
    joined = explain(
        "SELECT a.grp, SUM(a.value) FROM src a JOIN src b ON a.grp = b.grp GROUP BY a.grp ORDER BY 1",
        column=1,
    )
    assert page(joined)[:2] == ([(0, "value"), (1, "value"), (2, "value")], 3)
    assert page(joined, size=2)[:2] == ([(0, "value"), (1, "value")], 3)
    shared = explain("SELECT a.id, a.value + b.value FROM src a JOIN src b ON a.id = b.id ORDER BY a.id")
    assert page(shared)[:2] == ([(0, "id")], 1)
    shared = explain(
        "SELECT a.id, a.value + b.value FROM src a JOIN src b ON a.id = b.id ORDER BY a.id", column=1
    )
    assert page(shared)[:2] == ([(0, "value")], 1)


def test_page_counts_records_only_beyond_the_page(explain):
    result = explain("SELECT SUM(value + id) FROM src")
    everything = [(row, column) for row in range(5) for column in ("id", "value")]
    records, total, statements = page(result, size=10)
    assert (records, total) == (everything, 10)
    assert len(statements) == 1
    for offset, size in [(0, 4), (4, 4), (8, 4), (9, 1), (3, 100)]:
        records, total, statements = page(result, offset, size)
        assert (records, total) == (everything[offset : offset + size], 10)
        # A page reaching the last record proves the total: reading one more row finds none.
        assert len(statements) == (1 if offset + size >= 10 else 2)
    assert page(result, 10)[:2] == ([], 10)
    assert page(result, 50, 2)[:2] == ([], 10)


@pytest.mark.parametrize("query", ["SELECT SUM(value) FROM src", "SELECT SUM(value + id) FROM src"])
def test_deep_pages_read_the_same_records_as_branch_pages(explain, monkeypatch, query):
    result = explain(query)
    expected = [page(result, offset, 3)[:2] for offset in range(0, 12, 3)]
    assert expected[0][1] == len(result.contributions)
    # Beyond the rows read from each branch, a page sorts cell identities.
    monkeypatch.setattr("duckpad.lineage.BRANCH_ROWS", 0)
    assert [page(result, offset, 3)[:2] for offset in range(0, 12, 3)] == expected


def test_first_inputs_hold_the_first_record_of_each_column(explain):
    result = explain(
        "SELECT a.grp, SUM(a.value * b.id) FROM src a JOIN src b ON a.grp = b.grp GROUP BY a.grp ORDER BY 1",
        row=1,
        column=1,
    )
    first = Lineage.first_inputs(result.tracer.cursor, result.records, 8)
    assert [(c["row"], c["column"], c["value"]) for c in first] == [(3, "id", 4), (3, "value", 30)]
    whole = Lineage.page(result.tracer.cursor, result.records, 0, 100)["contributions"]
    assert first == [next(c for c in whole if c["column"] == column) for column in ("id", "value")]


def test_contributing_rows_are_whole_rows_listed_once(context, explain):
    def rows(result, offset=0, size=100, search=""):
        found = Lineage.rows(
            result.tracer.cursor, context.datasets["src"], result.records, offset, size, search
        )
        return [row["id"] for row in found["rows"]], found["count"], found["filtered_count"]

    single = explain("SELECT grp, SUM(value) FROM src GROUP BY grp ORDER BY grp", row=1, column=1)
    assert rows(single) == ([3, 4], 2, 2)
    # Two columns of one row, and rows repeated by a join, are one contributing row.
    several = explain("SELECT SUM(value + id) FROM src")
    assert rows(several) == ([0, 1, 2, 3, 4], 5, 5)
    assert rows(several, offset=3, size=1) == ([3], 5, 5)
    assert rows(several, offset=9) == ([], 5, 5)
    assert rows(several, search="Z") == ([3, 4], 5, 2)
    assert rows(several, offset=1, search="Z") == ([4], 5, 2)
    joined = explain(
        "SELECT a.grp, SUM(a.value) FROM src a JOIN src b ON a.grp = b.grp GROUP BY a.grp ORDER BY 1",
        column=1,
    )
    assert rows(joined) == ([0, 1, 2], 3, 3)
    assert rows(joined, offset=1, size=1, search="X") == ([1], 3, 2)


@pytest.mark.parametrize(
    ("search", "expected"),
    [("%", [0, 2]), ("_", [0, 3]), ("sale_10%", [0]), ("%%", [])],
)
def test_contributing_rows_search_matches_literal_text(context, explain, search, expected):
    labels = materialize(
        context,
        "labels",
        "SELECT * FROM (VALUES ('SALE_10%', 1), ('saleA100', 2), ('saleB10%', 3), ('Sale_100', 4)) "
        "t(label, amount)",
        source=True,
    )
    result = explain("SELECT SUM(amount) FROM labels")
    found = Lineage.rows(result.tracer.cursor, labels, result.records, 0, 100, search)
    assert [row["id"] for row in found["rows"]] == expected
    assert found["filtered_count"] == len(expected)
    assert found["count"] == 4


class Recording:
    """A cursor recording the statements it executes."""

    def __init__(self, cursor):
        self.cursor, self.statements = cursor, []

    def execute(self, query, parameters=None):
        self.statements.append(query)
        return self.cursor.execute(query, parameters)

    def __getattr__(self, name):
        return getattr(self.cursor, name)


def test_witnessed_rows_read_their_captured_identity(explain):
    witnessed = explain("SELECT id, value * 2 FROM src WHERE value > 5 ORDER BY id", row=2, column=1)
    assert witnessed.contributions == [("src", 2, "value")]
    # Witnesses identify the input rows: the step's output values are not compared.
    assert "_dp_value_" not in str(witnessed.records)
    joined = explain(
        "SELECT a.id, b.value FROM src a LEFT JOIN src b ON b.id = a.id + 1 ORDER BY a.id", row=4
    )
    assert joined.contributions == [("src", 4, "id")]
    assert "_dp_value_" not in str(joined.records)
    # Without witnesses every candidate row is compared with scalar values.
    scanned = explain("SELECT DISTINCT grp FROM src ORDER BY grp")
    assert "CROSS JOIN" not in str(scanned.records)


def test_operands_beside_rows_without_witnesses_compare_output_values(explain):
    # The witness identifies the input row, not which VALUES row produced the output row.
    result = explain(
        "SELECT id, x + SUM(value) OVER () AS d FROM src CROSS JOIN (VALUES (1), (2)) v(x) ORDER BY id, x",
        row=1,
        column=1,
    )
    assert result.tracer.dataset.witnesses
    assert result.tracer.operand_values == {"0": 2, "1": 240}


def test_window_operands_are_evaluated_beside_the_other_windows_of_the_step(context):
    # Added in storage order these values make 1, sorted by descending k they make 0.
    rows = "(1, 1e16::DOUBLE), (3, 1.0), (4, -1e16::DOUBLE), (2, 1.0)"
    materialize(context, "floats", f"SELECT * FROM (VALUES {rows}) v(k, x)", source=True)
    data = materialize(
        context, "shares", "SELECT k, RANK() OVER (ORDER BY k DESC) AS r, x - SUM(x) OVER () AS d FROM floats"
    )
    stored = context.db.execute(
        f'SELECT rowid, "{data.stored("d")}" FROM "{data.relation}" WHERE "{data.stored("k")}" = 3'
    ).fetchone()
    tracer = TraceQuery(context, context.db.cursor(), data, stored[0])
    tracer.trace(tracer.normalize(data), 2)
    assert tracer.operand_values == {"0": 1.0, "1": 0.0}
    assert tracer.operand_values["0"] - tracer.operand_values["1"] == stored[1]


def test_wide_rows_without_witnesses_are_matched_through_one_joined_row(explain):
    columns = ", ".join(f"value + {i} AS c{i}" for i in range(40))
    result = explain(f"SELECT DISTINCT grp, {columns} FROM src ORDER BY grp, c0", row=1, column=1)
    assert result.contributions == [("src", 1, "value"), ("src", 2, "value")]
    # One scalar subquery per compared column makes DuckDB planning superlinear.
    branch = str(result.records)
    assert branch.count("CROSS JOIN") == 1
    assert branch.count("(SELECT") < 10


@pytest.mark.parametrize(
    ("group", "keys", "row", "expected"),
    [("GROUP BY grp, category", 2, 1, 20), ("GROUP BY ROLLUP (grp, category)", 3, 2, 50 / 3)],
)
def test_operand_values_of_a_wide_group_read_only_the_captured_group(context, group, keys, row, expected):
    columns = ", ".join(f"SUM(value + {i}) AS c{i}" for i in range(40))
    query = f"SELECT grp, category, {columns}, ROUND(AVG(value), 1) AS mean FROM src {group} ORDER BY ALL"
    data = materialize(context, "wide", query)
    assert len(data.groups) == keys
    cursor = Recording(context.db.cursor())
    tracer = TraceQuery(context, cursor, data, row)
    contributions, _, _ = tracer.trace(tracer.normalize(data), len(data.columns) - 1)
    assert tracer.kind == "expression"
    assert tracer.operand_values == {"0": pytest.approx(expected)}
    assert contributions
    # Neither the other aggregates of the step nor its output values are evaluated.
    assert not [s for s in cursor.statements if "_dp_value_" in s or "c39" in s]


ORDER = [{"column": "id"}]


@pytest.mark.parametrize(
    ("name", "params", "column", "expected"),
    [
        ("join", {"condition": [{"left": "id", "right": "id"}]}, "right_id", ["id"]),
        ("filter", {"condition": {"column": "id", "operator": ">", "value": 0}}, "id", ["id"]),
        ("select_columns", {"columns": [{"source": "id", "name": "number"}]}, "number", ["id"]),
        ("clean_values", {"columns": [{"source": "grp", "trim": True}]}, "grp", ["grp"]),
        ("aggregate", {"measures": [{"function": "SUM", "column": "id", "alias": "total"}]}, "total", ["id"]),
        ("sort", {"order": ORDER}, "id", ["id"]),
        ("calculate", {"calculations": "id * 2 AS doubled"}, "doubled", ["id"]),
        ("sample", {"key": "id", "percent": 100}, "id", ["id"]),
        ("rank", {"order": ORDER}, "rank", ["id"]),
        ("running_total", {"order": ORDER, "value": "value"}, "running_total", ["value"]),
        ("deduplicate", {"keys": ["grp"], "order": ORDER}, "id", ["id"]),
        ("pivot", {"category": "category", "categories": ["X", "Y"], "value": "value"}, "X", ["value"]),
        ("unpivot", {"columns": ["id", "value"]}, "value", ["id"]),
        *[("union", {"mode": mode}, "id", ["id"]) for mode in ("ALL", "DISTINCT", "BY NAME", "ALL BY NAME")],
    ],
)
def test_guided_value_origin_matrix(context, tmp_path, name, params, column, expected):
    template = parse_template(BUILTINS[name])
    inputs = dict.fromkeys(template["inputs"], '"src"')
    (stmt,) = compile_template(
        template,
        params,
        inputs,
        {"result": "out"},
        {},
        tmp_path,
        input_schemas=dict.fromkeys(inputs, context.datasets["src"].columns),
    )
    result = materialize(context, "out", stmt["sql"], bindings=stmt["bindings"])
    tracer = TraceQuery(context, context.db, result, 0)
    index = [c["name"] for c in result.columns].index(column)
    records = tracer.trace(tracer.normalize(result), index).contributions
    origins = cells(tracer, records)
    assert sorted({name for _, _, name in origins}) == expected


@pytest.mark.parametrize(("mode", "distinct"), [("ALL BY NAME", False), ("BY NAME", True)])
def test_union_aligns_reordered_columns_and_padding_by_name(context, mode, distinct):
    materialize(context, "lhs", """SELECT * FROM (VALUES (1,'01'),(1,'01')) t("RowID", code)""", source=True)
    materialize(
        context,
        "rhs",
        """SELECT * FROM (VALUES (1,1,NULL::INT), (1,1,7)) t(CODE, rowid, extra)""",
        source=True,
    )
    query = f"SELECT * FROM lhs UNION {mode} SELECT * FROM rhs"
    out = materialize(context, "appended", query)
    native = context.db.execute(query).fetchall()
    assert sorted(context.db.execute("SELECT * FROM appended").fetchall(), key=str) == sorted(native, key=str)
    for row, code, extra in context.db.execute(
        "SELECT rowid,code,extra FROM appended_storage ORDER BY rowid"
    ).fetchall():
        trace = TraceQuery(context, context.db, out, row)
        tree = trace.normalize(out)
        records = trace.trace(tree, 1).contributions
        origins = cells(trace, records)
        code_calculation = trace.describe({"column": "code", **Lineage.page(context.db, records, 0)})
        records = trace.trace(tree, 2).contributions
        padded = cells(trace, records)
        extra_calculation = trace.describe({"column": "extra", **Lineage.page(context.db, records, 0)})
        if code == "01":
            expected = [("lhs", i, "code") for i in ([0, 1] if distinct else [row])]
            assert origins == expected
            assert not padded
            assert code_calculation["passthrough"]
            assert extra_calculation == {
                "operation": "literal",
                "formula": "NULL",
                "passthrough": False,
                **({"selection": ["UNION BY NAME"]} if distinct else {}),
            }
        else:
            pos = int(extra is not None)
            assert origins == [("rhs", pos, "CODE")]
            assert padded == [("rhs", pos, "extra")]
            assert not code_calculation["passthrough"]
            assert code_calculation["formula"] == 'CAST("CODE" AS TEXT)'


@pytest.mark.parametrize(
    ("fn", "ids"),
    [("SUM", [0, 1, 2]), ("AVG", [0, 1, 2]), ("MAX", [1, 2]), ("MIN", [0]), ("COUNT", [0, 1, 2])],
)
def test_pivot_only_reads_the_selected_bucket_and_tied_measure_cells(context, fn, ids):
    materialize(
        context,
        "sales",
        """SELECT * FROM (VALUES
        (NULL,1,3),(NULL,1,8),(NULL,1,8),(NULL,1,NULL),(NULL,2,8),('B',1,8)
        ) t(region, channel, amount)""",
        source=True,
    )
    q = f"""SELECT * FROM sales PIVOT ({fn}(amount) FOR channel IN ('1','01')) ORDER BY region NULLS FIRST"""
    out = materialize(context, "pivoted", q)
    assert not out.witnesses and not out.groups
    tracer = TraceQuery(context, context.db, out, 0)
    tree = tracer.normalize(out)
    records = tracer.trace(tree, 1).contributions
    assert cells(tracer, records) == [("sales", i, "amount") for i in ids]
    calculation = tracer.describe({"column": "1", **Lineage.page(context.db, records, 0)})
    assert calculation["operation"] == fn.lower()
    assert calculation["formula"] == f"{fn}(amount)"
    assert calculation["selection"] == ["region IS NULL", "CAST(channel AS TEXT) = '1'"]
    assert not cells(tracer, tracer.trace(tree, 2).contributions)
    assert cells(tracer, tracer.trace(tree, 0).contributions) == [("sales", i, "region") for i in range(5)]


def test_unpivot_preserves_null_cell_identity_across_duplicate_rows(context):
    materialize(
        context,
        "wide",
        """SELECT * FROM (VALUES (5,1,NULL::INT),(5,1,NULL::INT)) t(rowid,"a.b",b)""",
        source=True,
    )
    query = """SELECT * FROM wide UNPIVOT INCLUDE NULLS (measure FOR field IN ("a.b", b))"""
    out = materialize(context, "long", query)
    assert context.db.execute("SELECT * FROM long").fetchall() == context.db.execute(query).fetchall()
    for row in range(4):
        tracer = TraceQuery(context, context.db, out, row)
        tree = tracer.normalize(out)
        assert cells(tracer, tracer.trace(tree, 0).contributions) == [("wide", row // 2, "rowid")]
        assert not tracer.trace(tree, 1).contributions
        assert cells(tracer, tracer.trace(tree, 2).contributions) == [
            ("wide", row // 2, ["a.b", "b"][row % 2])
        ]


def test_unordered_append_never_infers_duplicate_occurrences_from_row_numbers(context):
    context.db.execute("SET preserve_insertion_order = false")
    out = materialize(context, "appended", "SELECT * FROM src UNION ALL SELECT * FROM src")
    assert out.append_boundary is None
    tracer = TraceQuery(context, context.db, out, 0)
    assert len(out.witnesses) == 2
    assert len(cells(tracer, tracer.trace(tracer.normalize(out), 0).contributions)) == 1
    out.witnesses = {}  # A generation created before row capture.
    with pytest.raises(Coverage, match="append boundary"):
        tracer.trace(tracer.normalize(out), 0)


def test_positional_append_uses_right_column_names_and_an_empty_left_boundary(context):
    materialize(context, "empty", "SELECT 0 AS x, 0 AS y WHERE FALSE", source=True)
    materialize(context, "swapped", "SELECT 2 AS y, 1 AS x", source=True)
    out = materialize(context, "appended", "SELECT * FROM empty UNION ALL SELECT * FROM swapped")
    assert out.append_boundary == 0 and not out.witnesses
    tracer = TraceQuery(context, context.db, out, 0)
    tree = tracer.normalize(out)
    assert cells(tracer, tracer.trace(tree, 0).contributions) == [("swapped", 0, "y")]
    assert cells(tracer, tracer.trace(tree, 1).contributions) == [("swapped", 0, "x")]


def test_deduplicate_keeps_the_stored_winner_and_all_competing_null_keys(context):
    materialize(
        context,
        "tied",
        """SELECT * FROM (VALUES
        (1, NULL, 5),(2, NULL, 5),(3, 'B', 5)) t(rowid, grp, score)""",
        source=True,
    )
    out = materialize(
        context, "chosen", "SELECT * FROM tied QUALIFY row_number() OVER (PARTITION BY grp ORDER BY score)=1"
    )
    row, winner = context.db.execute(
        f'SELECT rowid,"{out.stored("rowid")}" FROM chosen_storage WHERE grp IS NULL'
    ).fetchone()
    tracer = TraceQuery(context, context.db, out, row)
    trace = tracer.trace(tracer.normalize(out), 0)
    assert cells(tracer, trace.contributions) == [("tied", winner - 1, "rowid")]
    assert cells(tracer, trace.context) == [("tied", i, c) for i in (0, 1) for c in ("grp", "score")]


def test_collation_does_not_attribute_a_spelling_to_a_different_source_value(context):
    for table, name in (("lhs", "Abc"), ("rhs", "abc")):
        materialize(context, table, f"SELECT '{name}' COLLATE nocase AS label, 1 AS n", source=True)
    output = materialize(context, "merged", "SELECT * FROM lhs UNION SELECT * FROM rhs")
    assert output.count == 1
    tracer = TraceQuery(context, context.db, output, 0)
    tree = tracer.normalize(output)
    with pytest.raises(Coverage, match="selected spelling"):
        tracer.trace(tree, 0)
    assert cells(tracer, tracer.trace(tree, 1).contributions) == [("lhs", 0, "n"), ("rhs", 0, "n")]


@pytest.mark.parametrize(
    ("left", "right"),
    [
        # Keys unique on both sides among matching tuples.
        ("(1),(2),(3),(1)", "(2),(3),(4)"),
        ("(1),(2),(1)", "(1),(2)"),
        ("(1),(2)", "(1),(1)"),
        ("(1),(1),(1),(2),(1)", "(1),(2),(1),(2)"),
        ("(NULL),(NULL),(5)", "(NULL),(6),(NULL)"),
    ],
)
@pytest.mark.parametrize("mode", ["INTERSECT ALL", "EXCEPT ALL"])
@pytest.mark.parametrize("clause", ["", " ORDER BY k NULLS FIRST LIMIT 2"])
def test_bag_pairing_ranks_equal_occurrences_in_input_order(context, left, right, mode, clause):
    for name, rows in (("lhs", left), ("rhs", right)):
        materialize(context, name, f"SELECT * FROM (VALUES {rows}) t(k)", source=True)
    query = f"SELECT * FROM lhs {mode} SELECT * FROM rhs{clause}"
    out = materialize(context, "out", query)
    # The run stores the native result, without pairing occurrences.
    assert not out.witnesses and out.storage == "out_storage"
    stored = [k for (k,) in context.db.execute("SELECT k FROM out_storage ORDER BY rowid").fetchall()]
    native = [k for (k,) in context.db.execute(query).fetchall()]
    assert sorted(stored, key=str) == sorted(native, key=str)
    inputs = {
        n: [k for (k,) in context.db.execute(f"SELECT k FROM {n}_storage ORDER BY rowid").fetchall()]
        for n in ("lhs", "rhs")
    }
    paired = set()
    for row, value in enumerate(stored):
        # The k-th output occurrence of a value is its k-th left occurrence and, for
        # INTERSECT ALL, its k-th right one. EXCEPT ALL keeps the last left occurrences.
        rank = stored[: row + 1].count(value)
        expected = []
        for name in ("lhs", "rhs") if mode == "INTERSECT ALL" else ("lhs",):
            equal = [i for i, k in enumerate(inputs[name]) if k == value]
            cancelled = len(equal) - stored.count(value) if mode == "EXCEPT ALL" else 0
            expected.append((name, equal[cancelled + rank - 1], "k"))
        tracer = TraceQuery(context, context.db, out, row)
        assert cells(tracer, tracer.trace(tracer.normalize(out), 0).contributions) == expected
        assert not paired.intersection(expected)
        paired.update(expected)


def test_generations_captured_with_their_pairs_keep_them(context):
    for name in ("lhs", "rhs"):
        materialize(context, name, "SELECT * FROM (VALUES (1),(1)) t(k)", source=True)
    # Before trace-time pairing, the run stored the input rows paired with each output row.
    context.db.execute("CREATE TABLE out_storage AS SELECT * FROM (VALUES (1, 1, 0), (1, 0, 1)) t(k, l, r)")
    plan = {"storage": "out_storage", "columns": [{"name": "k", "type": "INTEGER"}]}
    columns, column_map, _ = publish_view(context.db, "out", plan)
    out = Dataset(
        id="out",
        node="out",
        port="result",
        columns=columns,
        count=2,
        run="run",
        query="SELECT * FROM lhs INTERSECT ALL SELECT * FROM rhs",
        bindings={},
        dependencies={"lhs": "lhs", "rhs": "rhs"},
        fingerprint="fingerprint",
        storage="out_storage",
        column_map=column_map,
        witnesses={"left": {"dataset": "lhs", "column": "l"}, "right": {"dataset": "rhs", "column": "r"}},
    )
    context.datasets["out"] = out
    for row, expected in ((0, [("lhs", 1, "k"), ("rhs", 0, "k")]), (1, [("lhs", 0, "k"), ("rhs", 1, "k")])):
        tracer = TraceQuery(context, context.db, out, row)
        assert cells(tracer, tracer.trace(tracer.normalize(out), 0).contributions) == expected


def records(tracer, query):
    """Contributing cells with their JSON values, as (node, stored row, value)."""
    return tracer.cursor.execute(f"SELECT node, row_id, value FROM ({query}) c").fetchall() if query else []


@pytest.mark.parametrize("mode", ["INTERSECT ALL", "EXCEPT ALL"])
def test_bag_pairing_keeps_the_left_spelling_under_a_collation(context, mode):
    rows = "('a'),('A'),('A'),('b'),('a')"
    materialize(context, "lhs", f"SELECT v COLLATE nocase AS v FROM (VALUES {rows}) t(v)", source=True)
    materialize(context, "rhs", "SELECT * FROM (VALUES ('A'),('a'),('a')) t(v)", source=True)
    out = materialize(context, "out", f"SELECT * FROM lhs {mode} SELECT * FROM rhs")
    stored = context.db.execute("SELECT rowid, v FROM out_storage ORDER BY rowid").fetchall()
    assert len(stored) == (3 if mode == "INTERSECT ALL" else 2)
    lefts, rights = set(), set()
    for row, value in stored:
        tracer = TraceQuery(context, context.db, out, row)
        trace = tracer.trace(tracer.normalize(out), 0)
        # The left occurrence supplies the stored spelling, each occurrence once.
        ((_, left, spelling),) = [r for r in records(tracer, trace.contributions) if r[0] == "lhs"]
        assert spelling == f'"{value}"' and left not in lefts
        lefts.add(left)
        if mode == "INTERSECT ALL":
            # The paired right occurrence is equal under the collation; another spelling is context.
            paired = records(tracer, trace.contributions) + records(tracer, trace.context)
            ((_, right, _),) = [r for r in paired if r[0] == "rhs"]
            assert right not in rights
            rights.add(right)
    assert len(rights) == (3 if mode == "INTERSECT ALL" else 0)


def test_witnesses_are_integers_when_every_identity_fits_in_32_bits(context):
    assert narrowest_identity(2**31) == "INTEGER"
    assert narrowest_identity(2**31 + 1) == "BIGINT"
    sparse = context.datasets["src"]
    for span, kind in ((2**31, "INTEGER"), (2**31 + 1, "BIGINT")):
        # A sparse view states the exclusive bound of its identities: no scan is needed.
        sparse.row_span = span
        assert identity_type(context.db, sparse) == kind
    sparse.row_span = None
    assert identity_type(context.db, sparse) == "INTEGER"
    context.db.execute("BEGIN")
    # Rows added in an open transaction have identities far beyond 32 bits.
    local = materialize(context, "local", SOURCE, source=True)
    assert identity_type(context.db, local) == "BIGINT"
    context.db.execute("ROLLBACK")


@pytest.mark.parametrize(
    ("query", "column"),
    [
        ("SELECT id, value * 2 AS doubled FROM src WHERE value > 10", 1),
        ("SELECT a.id, b.value FROM src a JOIN src b ON a.grp = b.grp WHERE b.id > a.id", 1),
        ("SELECT * FROM src QUALIFY row_number() OVER (PARTITION BY grp ORDER BY value DESC, id) = 1", 2),
        ("SELECT * FROM src UNPIVOT (v FOR field IN (id, value))", 3),
        ("PIVOT src ON category IN ('X', 'Z') USING first(value ORDER BY value DESC) AS top GROUP BY grp", 1),
        ("SELECT * FROM src UNION ALL SELECT * FROM src ORDER BY value DESC", 2),
        # Tied ordering: the selected neighbor's identity is stored next to the witness.
        ("SELECT id, lag(value) OVER (PARTITION BY grp ORDER BY value) AS previous FROM src", 1),
    ],
)
def test_integer_and_bigint_witnesses_trace_the_same_cells(context, monkeypatch, query, column):
    traced = {}
    for kind, bound in (("INTEGER", materialization.INTEGER_IDENTITIES), ("BIGINT", 0)):
        monkeypatch.setattr(materialization, "INTEGER_IDENTITIES", bound)
        name = "out_" + kind.lower()
        out = materialize(context, name, query)
        types = {r[0]: r[1] for r in context.db.execute(f"DESCRIBE {name}_storage").fetchall()}
        assert out.witnesses
        hidden = [w["column"] for w in out.witnesses.values()]
        hidden += [c for w in out.witnesses.values() for c in w.get("navigation", {}).values()]
        assert {types[c] for c in hidden} == {kind}
        public = ", ".join(f'"{out.stored(c["name"])}"' for c in out.columns)
        values = context.db.execute(f"SELECT {public} FROM {name}_storage ORDER BY rowid").fetchall()
        traced[kind] = []
        for row, record in enumerate(values):
            tracer = TraceQuery(context, context.db, out, row)
            origin = cells(tracer, tracer.trace(tracer.normalize(out), column).contributions)
            traced[kind].append((str(record), [(node.split("_")[0], *rest) for node, *rest in origin]))
    assert any(origin for _, origin in traced["INTEGER"])
    assert sorted(traced["INTEGER"]) == sorted(traced["BIGINT"])


def test_offset_identities_of_a_composed_append_exceed_32_bits_without_overflow(context):
    lhs = materialize(context, "lhs", "SELECT 1 AS k", source=True)
    rhs = materialize(context, "rhs", "SELECT * FROM range(4) t(k)", source=True)
    # A sparse left view reserves identities up to the INTEGER limit.
    lhs.row_span = materialization.INTEGER_IDENTITIES - 2
    query = sqlglot.parse_one("SELECT * FROM lhs UNION ALL SELECT * FROM rhs", read="duckdb")
    plan = plan_materialization(context.db, {"table": "out", "sql": query.sql("duckdb"), "bindings": {}}, {})
    identity, span = view_identity(context.db, query, plan, {"lhs": lhs, "rhs": rhs})
    types = {r[0]: r[1] for r in context.db.execute(f"DESCRIBE {plan['query']}").fetchall()}
    assert {types[w["column"]] for w in plan["witnesses"].values()} == {"INTEGER"}
    identities = context.db.execute(f"SELECT {identity} FROM ({plan['query']}) ORDER BY 1").fetchall()
    assert [i for (i,) in identities] == [0, *(lhs.row_span + k for k in range(4))]
    assert span == lhs.row_span + 4
