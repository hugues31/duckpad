import logging
import threading
import time

import duckdb
import pytest
from helpers import pipeline, wait_run

from duckpad.trace import Coverage, TraceQuery
from duckpad.util import Problem, qi

# A statement that would run for days.
ENDLESS = "SELECT sum(a.range * b.range) FROM range(100000000) a, range(100000000) b"


# Constructs whose exact contributions test_trace.py asserts are not repeated here.
@pytest.mark.parametrize(
    ("query", "column", "expected"),
    [
        ("SELECT grp, AVG(value) AS total FROM {{ source }} GROUP BY grp ORDER BY grp;", "total", 3),
        ("SELECT grp, MIN(value) AS total FROM {{ source }} GROUP BY grp ORDER BY grp;", "total", 1),
        (
            "SELECT category FROM {{ source }} INTERSECT SELECT category FROM {{ source }} WHERE id=1;",
            "category",
            3,
        ),
        ("SELECT id, MIN(value) OVER (PARTITION BY grp) AS total FROM {{ source }} ORDER BY id;", "total", 1),
        (
            "SELECT id, FIRST_VALUE(value) OVER (PARTITION BY grp ORDER BY id) AS total FROM {{ source }} ORDER BY id;",
            "total",
            1,
        ),
        (
            "SELECT id, LEAD(value) OVER (PARTITION BY grp ORDER BY id) AS total FROM {{ source }} ORDER BY id;",
            "total",
            1,
        ),
    ],
)
def test_extended_lineage_baseline(services, tmp_path, query, column, expected):
    worktree, preview, lineage = pipeline(services, tmp_path, query)
    result = lineage.explain(worktree, "dev", preview["id"], 0, column)
    assert result["complete"], result
    assert result["total"] == expected, result


def test_aggregate_pagination_is_independent_of_preview_limit(services, tmp_path):
    worktree, preview, lineage = pipeline(services, tmp_path, "SELECT SUM(value) AS total FROM {{ source }};")
    first = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    second = lineage.explain(worktree, "dev", preview["id"], 0, "total", offset=5)
    assert first["complete"], first
    assert first["total"] == second["total"] == 9
    assert len(first["contributions"]) == 5
    assert len(second["contributions"]) == 4
    assert not {c["row"] for c in first["contributions"]} & {c["row"] for c in second["contributions"]}
    larger = lineage.explain(worktree, "dev", preview["id"], 0, "total", page_size=100)
    assert len(larger["contributions"]) == 9
    rows = lineage.contributing_rows(
        worktree, "dev", preview["id"], 0, "total", first["contributions"][0]["dataset"], page_size=100
    )
    assert rows["dataset"] == first["contributions"][0]["dataset"]
    assert len(rows["rows"]) == rows["count"] == rows["filtered_count"] == 9
    assert [c["name"] for c in rows["columns"]] == ["id", "grp", "value", "category"]


def test_mixed_window_keeps_current_row_and_each_full_operand(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT id, value / SUM(value) OVER () + AVG(value) OVER () AS share FROM {{ source }} ORDER BY id",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 1, "share")
    assert result["complete"], result
    scalar, total, average = result["operands"]
    assert scalar["value"] == 20
    assert scalar["contributions"][0]["row"] == 1
    assert total["value"] == 380 and total["total"] == 9
    assert average["value"] == pytest.approx(380 / 9)
    assert "SUM" not in result["calculation"]["evaluated"]
    page = lineage.explain(worktree, "dev", preview["id"], 1, "share", operand=total["id"], offset=5)
    assert len(page["contributions"]) == 4
    assert page["value"] == result["value"]


def test_mixed_group_aggregates_keep_separate_contributions(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT grp, SUM(value) / COUNT(value) AS mean FROM {{ source }} GROUP BY grp ORDER BY grp",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "mean")
    assert result["complete"], result
    assert [p["value"] for p in result["operands"]] == [50, 3]
    assert result["calculation"]["evaluated"] == "50 / 3"


def test_a_cell_of_an_aggregate_over_hundreds_of_columns_is_explained(services, tmp_path):
    # Comparing the explained row's 300 values once took minutes: the captured group
    # identifies the row, and the explanation reads only the explained column.
    sensors = [f"s{i:03d}" for i in range(300)]
    rows = [[i, "AB"[i % 2], *((i * (k + 3)) % 97 for k in range(300))] for i in range(40)]
    data = "\n".join(",".join(map(str, row)) for row in [["id", "site", *sensors], *rows]) + "\n"
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT site, COUNT(*) AS readings, ROUND(AVG(COLUMNS('^s\\d+$')), 2) "
        "FROM {{ source }} GROUP BY ALL ORDER BY ALL;",
        data=data,
    )
    assert len(preview["columns"]) == 302
    result = lineage.explain(worktree, "dev", preview["id"], 1, "s150")
    assert result["complete"], result["warnings"]
    expected = [row[152] for row in rows if row[1] == "B"]
    [average] = result["operands"]
    assert average["value"] == pytest.approx(sum(expected) / len(expected))
    assert result["value"] == round(sum(expected) / len(expected), 2)
    assert result["total"] == 20
    assert {c["column"] for c in result["contributions"]} == {"s150"}


@pytest.mark.parametrize(
    ("query", "row"),
    [
        # A scalar subquery reads another relation: it is not an operand of the row.
        ("SELECT id, value / (SELECT SUM(value) FROM {{ source }}) AS d FROM {{ source }} ORDER BY id", 1),
        (
            "SELECT grp, SUM(value) * (SELECT COUNT(*) FROM {{ source }}) AS d FROM {{ source }} GROUP BY grp",
            0,
        ),
        # A GROUP BY expression stays one operand.
        ("SELECT upper(grp) || COUNT(*) AS d FROM {{ source }} GROUP BY upper(grp) ORDER BY 1", 0),
        # Operands that the captured row cannot identify fall back to the whole expression.
        ("SELECT DISTINCT grp, value * 0 + SUM(value) OVER (PARTITION BY grp) AS d FROM {{ source }}", 0),
    ],
)
def test_operands_never_make_a_covered_expression_incomplete(services, tmp_path, query, row):
    worktree, preview, lineage = pipeline(services, tmp_path, query)
    result = lineage.explain(worktree, "dev", preview["id"], row, "d")
    assert result["complete"], result["warnings"]


def test_a_distinct_group_narrows_only_its_own_operand(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT COUNT(DISTINCT category) * 100 + SUM(value) AS d FROM {{ source }}",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "d")
    distinct, total = result["operands"]
    assert distinct["operation"] == "count_distinct" and distinct["group_total"] == 7
    assert "kind" not in distinct and distinct["contributions"] == []
    assert total["total"] == 9
    group = distinct["groups"][0]["key"]
    page = lineage.explain(worktree, "dev", preview["id"], 0, "d", group=group, operand=distinct["id"])
    assert page["complete"], page["warnings"]
    assert page["total"] == distinct["groups"][0]["rows"]


def test_unselected_group_keys_distinguish_equal_aggregate_results(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT COUNT(*) AS n FROM {{ source }} GROUP BY id % 3 ORDER BY id % 3;"
    )
    results = [lineage.explain(worktree, "dev", preview["id"], row["id"], "n") for row in preview["rows"]]
    assert all(result["complete"] and result["total"] == 3 for result in results), results
    identities = [{item["row"] for item in result["contributions"]} for result in results]
    assert identities[0].isdisjoint(identities[1]) and identities[1].isdisjoint(identities[2])


def test_user_rowid_column_does_not_replace_stable_storage_identity(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT 99 AS rowid, category FROM {{ source }} WHERE grp='A' ORDER BY id;"
    )
    assert [r["id"] for r in preview["rows"]] == [0, 1, 2]
    assert [r["values"][0] for r in preview["rows"]] == [99, 99, 99]
    result = lineage.explain(worktree, "dev", preview["id"], 1, "category")
    assert result["complete"] and result["total"] == 1, result
    assert result["contributions"][0]["row"] == 1


def test_distinct_window_groups_retain_duplicate_cell_identity(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT id, COUNT(DISTINCT category) OVER (PARTITION BY grp) AS n FROM {{ source }} ORDER BY id;",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "n")
    # The step keeps its construct; its distinct values have their own fields.
    assert result["complete"] and result["kind"] == "window", result
    assert result["group_total"] == 2 and result["groups"][0]["rows"] == 2
    group = lineage.explain(worktree, "dev", preview["id"], 0, "n", group=result["groups"][0]["key"])
    assert group["total"] == 2, group
    assert {c["row"] for c in group["contributions"]} == {0, 1}


def test_distinct_count_pages_more_than_five_groups_and_duplicate_rows(services, tmp_path):
    from helpers import pipeline

    worktree, _, lineage = pipeline(
        services, tmp_path, "SELECT COUNT(DISTINCT category) AS n FROM {{ source }};"
    )
    source = tmp_path / "input.csv"
    values = ["A"] * 7 + list("BCDEFGH")
    source.write_text("id,grp,value,category\n" + "".join(f"{i},G,{i},{v}\n" for i, v in enumerate(values)))
    store, _, _, engine = services
    assert wait_run(store, engine.launch(worktree, "dev"))["status"] == "success"
    preview = engine.preview(worktree, "dev", "query")
    first = lineage.explain(worktree, "dev", preview["id"], 0, "n")
    next_groups = lineage.explain(worktree, "dev", preview["id"], 0, "n", offset=5)
    # The step stays an aggregate; its distinct values come first, without contributions.
    assert first["kind"] == "aggregate" and first["calculation"]["operation"] == "count_distinct"
    assert first["total"] == 0 and first["contributions"] == []
    assert first["group_total"] == next_groups["group_total"] == 8
    assert len(first["groups"]) == 5 and len(next_groups["groups"]) == 3
    group = first["groups"][0]
    assert group["rows"] == 7
    cells = lineage.explain(worktree, "dev", preview["id"], 0, "n", group=group["key"])
    next_cells = lineage.explain(worktree, "dev", preview["id"], 0, "n", group=group["key"], offset=5)
    assert cells["kind"] == "aggregate" and cells["group"] == "A" and "groups" not in cells
    assert cells["total"] == next_cells["total"] == 7
    assert len(cells["contributions"]) == 5 and len(next_cells["contributions"]) == 2
    assert {c["row"] for c in cells["contributions"]}.isdisjoint(
        c["row"] for c in next_cells["contributions"]
    )


@pytest.mark.parametrize("value", ["'ab'::BLOB", "INTERVAL 1 DAY", "MAP {'key': 1}"])
def test_rows_with_values_that_have_no_sql_literal_are_explained(services, tmp_path, value):
    worktree, preview, lineage = pipeline(
        services, tmp_path, f"SELECT id, {value} AS extra FROM {{{{ source }}}} WHERE grp='A' ORDER BY id;"
    )
    result = lineage.explain(worktree, "dev", preview["id"], 1, "id")
    assert result["complete"], result
    assert [c["row"] for c in result["contributions"]] == [1]


def test_binary_group_keys_are_explained(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT CAST(grp AS BLOB) AS grp, SUM(value) AS total FROM {{ source }} GROUP BY 1 ORDER BY 1;",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    assert result["complete"], result
    assert result["total"] == 3


@pytest.mark.parametrize(
    ("query", "passthrough", "evaluated", "value"),
    [
        ("SELECT value AS result FROM {{ source }} WHERE id=1", True, "10", 10),
        ("SELECT value * 1 AS result FROM {{ source }} WHERE id=1", False, "10 * 1", 10),
        ("SELECT value * 2 + id AS result FROM {{ source }} WHERE id=1", False, "10 * 2 + 1", 21),
        ("SELECT 0 AS result FROM {{ source }} WHERE id=1", False, "0", 0),
    ],
)
def test_calculation_description_uses_the_expression_and_captured_operands(
    services, tmp_path, query, passthrough, evaluated, value
):
    worktree, preview, lineage = pipeline(services, tmp_path, query)
    result = lineage.explain(worktree, "dev", preview["id"], 0, "result")
    assert result["complete"], result
    assert result["value"] == value
    assert result["calculation"]["passthrough"] is passthrough
    assert result["calculation"]["evaluated"] == evaluated


def test_aggregate_description_does_not_present_one_page_as_the_whole_calculation(services, tmp_path):
    worktree, preview, lineage = pipeline(services, tmp_path, "SELECT SUM(value) AS total FROM {{ source }}")
    result = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    assert result["total"] == 9 and len(result["contributions"]) == 5
    assert result["calculation"] == {"operation": "sum", "formula": "SUM(value)", "passthrough": False}


def test_compound_aggregate_does_not_claim_to_sum_the_raw_input_values(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT SUM(value * 2) AS total FROM {{ source }} WHERE grp='A'"
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    assert result["value"] == 100
    assert result["calculation"] == {
        "operation": "expression",
        "formula": "SUM(value * 2)",
        "passthrough": False,
        "selection": ["grp = 'A'"],
    }


def test_self_join_operands_use_the_captured_side_instead_of_matching_values(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services,
        tmp_path,
        "SELECT a.value - b.value AS difference FROM {{ source }} a JOIN {{ source }} b ON b.id=a.id+1 WHERE a.id=1",
    )
    result = lineage.explain(worktree, "dev", preview["id"], 0, "difference")
    assert result["complete"], result
    assert result["value"] == -10
    assert result["calculation"]["formula"] == "a.value - b.value"
    assert result["calculation"]["evaluated"] == "10 - 20"


def test_group_selection_is_read_from_the_executed_row(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT grp, SUM(value) AS total FROM {{ source }} GROUP BY grp ORDER BY grp"
    )
    first = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    second = lineage.explain(worktree, "dev", preview["id"], 1, "total")
    assert first["calculation"]["selection"] == ["grp = 'A'"]
    assert second["calculation"]["selection"] == ["grp = 'B'"]


def explain_in_background(services, tmp_path, monkeypatch, trace):
    """Start an explanation whose trace is `trace`; return its thread, outcome and cancellation."""
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT id, value * 2 AS twice FROM {{ source }};"
    )
    monkeypatch.setattr(TraceQuery, "trace", trace)
    canceled, outcome = threading.Event(), {}

    def run():
        try:
            lineage.explain(worktree, "dev", preview["id"], 0, "twice", canceled=canceled)
        except Problem as error:
            outcome["status"] = error.status

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome, lambda: lineage.abandon(worktree, "dev", canceled)


def test_an_abandoned_explanation_interrupts_its_running_statement(services, tmp_path, monkeypatch):
    running = threading.Event()

    def trace(self, *args, **kwargs):
        running.set()
        self.cursor.execute(ENDLESS).fetchall()

    thread, outcome, abandon = explain_in_background(services, tmp_path, monkeypatch, trace)
    assert running.wait(30)
    deadline = time.monotonic() + 30
    # As the API does: an interruption that precedes the statement is lost.
    while thread.is_alive() and time.monotonic() < deadline:
        abandon()
        thread.join(0.25)
    assert not thread.is_alive()
    assert outcome == {"status": 409}


def test_an_abandoned_explanation_starts_no_further_statement(services, tmp_path, monkeypatch):
    def trace(self, *args, **kwargs):
        canceled = next(iter(self.context.lineage.values()))["canceled"]
        assert canceled.wait(30)
        # DuckDB would forget an interruption that arrived between two statements.
        self.cursor.execute(ENDLESS).fetchall()

    thread, outcome, abandon = explain_in_background(services, tmp_path, monkeypatch, trace)
    abandon()
    thread.join(30)
    assert not thread.is_alive()
    assert outcome == {"status": 409}


def test_a_long_explanation_stops_after_the_lineage_timeout(services, tmp_path, monkeypatch):
    monkeypatch.setattr("duckpad.execution.samples.LINEAGE_TIMEOUT", 0.5, raising=False)

    def trace(self, *args, **kwargs):
        self.cursor.execute(ENDLESS).fetchall()

    thread, outcome, abandon = explain_in_background(services, tmp_path, monkeypatch, trace)
    thread.join(30)
    stopped = not thread.is_alive()
    while thread.is_alive():
        abandon()
        thread.join(0.25)
    assert stopped
    assert outcome == {"status": 422}


def test_an_explanation_registers_every_node_it_reads_at_once(services, tmp_path):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT id, value * 2 AS twice FROM {{ source }};"
    )
    registered = []

    class Requests(dict):
        def __setitem__(self, key, request):
            registered.append(set(request["nodes"]))
            super().__setitem__(key, request)

    services[3].context(worktree, "dev").lineage = Requests()
    assert lineage.explain(worktree, "dev", preview["id"], 0, "twice")["complete"]
    # A recalculation of a node it reads must find it as soon as it is registered.
    assert registered == [{"source", "query"}]


@pytest.mark.parametrize(
    "error",
    [
        Coverage("Not covered"),
        TypeError("An internal error"),
        duckdb.CatalogException("The table was dropped"),
        Problem("Row not found", 404),
    ],
)
def test_every_failure_of_a_replaced_generation_answers_409(services, tmp_path, monkeypatch, error):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT id, value * 2 AS twice FROM {{ source }};"
    )
    context = services[3].context(worktree, "dev")

    def trace(self, *args, **kwargs):
        # A rerun replaced the result while it was explained.
        context.datasets.pop(preview["id"])
        raise error

    monkeypatch.setattr(TraceQuery, "trace", trace)
    with pytest.raises(Problem) as raised:
        lineage.explain(worktree, "dev", preview["id"], 0, "twice")
    assert raised.value.status == 409


def test_an_internal_error_is_reported_apart_from_unsupported_sql(services, tmp_path, monkeypatch, caplog):
    worktree, preview, lineage = pipeline(
        services, tmp_path, "SELECT id, value * 2 AS twice FROM {{ source }};"
    )

    def trace(self, *args, **kwargs):
        raise TypeError("An internal error")

    monkeypatch.setattr(TraceQuery, "trace", trace)
    with caplog.at_level(logging.WARNING):
        result = lineage.explain(worktree, "dev", preview["id"], 0, "twice")
    assert not result["complete"]
    assert result["coverage_category"] == "internal_error"
    assert any(record.levelno == logging.WARNING and record.exc_info for record in caplog.records)


def source_cells(lineage, worktree, dataset, row, column):
    """The source cells a complete explanation reaches, followed through intermediate relations."""
    result = lineage.explain(worktree, "dev", dataset, row, column, page_size=100)
    if not result["complete"]:
        return None
    cells = set()
    for c in result["contributions"]:
        reached = (
            {(c["row"], c["column"])}
            if c["node"] == "source"
            else source_cells(lineage, worktree, c["dataset"], c["row"], c["column"])
        )
        if reached is None:
            return None
        cells |= reached
    return frozenset(cells)


@pytest.mark.parametrize(
    ("step", "query"),
    [
        (
            "duckpad.materialize.qualify_query",
            "SELECT a.id, b.value FROM {{ source }} a JOIN {{ source }} b ON a.grp=b.grp AND a.id<b.id;",
        ),
        (
            "duckpad.set_stages.view_identity",
            "WITH kept AS (SELECT category AS value FROM {{ source }} WHERE id>2) "
            "SELECT value FROM kept INTERSECT SELECT category FROM {{ source }} WHERE value>20;",
        ),
    ],
)
def test_a_failing_capture_runs_the_statement_as_written(
    services, tmp_path, monkeypatch, caplog, step, query
):
    worktree, preview, lineage = pipeline(services, tmp_path, query)
    expected = {}
    for row in preview["rows"]:
        cells = source_cells(lineage, worktree, preview["id"], row["id"], "value")
        assert cells is not None
        expected.setdefault(tuple(row["values"]), set()).add(cells)

    def broken(*args, **kwargs):
        raise TypeError("A rewrite failed")

    monkeypatch.setattr(step, broken)
    with caplog.at_level(logging.WARNING):
        worktree, preview, lineage = pipeline(services, tmp_path, query)
    monkeypatch.undo()
    assert any(record.levelno == logging.WARNING and record.exc_info for record in caplog.records)
    context = services[3].context(worktree, "dev")
    source = context.outputs["source"]["result"]
    native = context.db.execute(query.replace("{{ source }}", qi(source.table))).fetchall()
    assert sorted(tuple(row["values"]) for row in preview["rows"]) == sorted(native)
    assert not [d for d in context.datasets.values() if d.id.startswith("set_stage_")]
    # Without its capture, the step's lineage is either replayed exactly or reported as incomplete.
    for row in preview["rows"]:
        cells = source_cells(lineage, worktree, preview["id"], row["id"], "value")
        assert cells is None or cells in expected[tuple(row["values"])]
