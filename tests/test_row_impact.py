"""Forward lineage proves membership and rejection from immutable captured results."""

import logging
import threading

import duckdb
import pytest
from helpers import join_run, pipeline
from test_lineage import ENDLESS
from test_trace import SOURCE, materialize

from duckpad.datasets import Context
from duckpad.example import create_example
from duckpad.execution.contexts import cancel_lineage
from duckpad.row_impact import trace
from duckpad.row_impact_match import Matcher
from duckpad.trace import Coverage
from duckpad.util import Problem


@pytest.fixture
def context():
    with duckdb.connect() as db:
        result = Context("worktree", "dev", db)
        materialize(result, "src", SOURCE, source=True)
        yield result


def matched(context, query, row=0):
    data = materialize(context, "target", query)
    matcher = Matcher(context, context.db, data, context.datasets["src"], row)
    query, parameters, metadata = matcher.match()
    rows = context.db.execute(query, parameters).fetchall()
    return matcher, rows, metadata


def test_filter_reason_uses_captured_values(context):
    matcher, rows, _ = matched(context, "SELECT * FROM src WHERE value > 20")
    assert rows == []
    assert matcher.rejection() == {
        "kind": "where",
        "condition": "value > 20",
        "evaluated": "10 > 20",
        "cells": [{"node": "src", "port": "result", "row": 0, "dataset": "src", "column": "value"}],
        "result": False,
    }


def test_inner_join_missing_key_and_duplicate_rows(context):
    materialize(context, "other", "SELECT 2 AS id FROM range(8)", source=True)
    matcher, rows, _ = matched(context, "SELECT a.* FROM src a JOIN other b ON a.id=b.id")
    assert not rows
    reason = matcher.rejection()
    assert reason["kind"] == "join" and reason["missing_node"] == "other"
    assert reason["evaluated"] == "1 = b.id"
    matcher = Matcher(context, context.db, context.datasets["target"], context.datasets["src"], 1)
    query, params, _ = matcher.match()
    assert len(context.db.execute(query, params).fetchall()) == 8


@pytest.mark.parametrize(
    "query",
    [
        "SELECT grp, sum(value) AS total FROM src GROUP BY grp",
        "SELECT grp, sum(value) AS total FROM src GROUP BY ALL",
        "SELECT sum(value) FROM src",
    ],
)
def test_group_membership(context, query):
    matcher, rows, _ = matched(context, query)
    assert len(rows) == 1
    details = matcher.group_details(rows[0][0])
    assert details["other_rows"] == (2 if "GROUP" in query else 4)


def test_having_rejection_evaluates_the_whole_group(context):
    _, rows, metadata = matched(
        context, "SELECT grp, sum(value) AS total FROM src GROUP BY grp HAVING sum(value)>60"
    )
    assert not rows
    assert metadata["reason"]["kind"] == "having"
    assert metadata["reason"]["evaluated"] == "50 > 60"
    assert metadata["reason"]["result"] is False


def test_distinct_tuple_mapping(context):
    _, rows, _ = matched(context, "SELECT DISTINCT grp FROM src")
    assert len(rows) == 1


def test_distinct_join_conditions_use_the_followed_row(context):
    materialize(context, "other", "SELECT id FROM src WHERE id IN (2, 4)", source=True)
    matcher, rows, _ = matched(context, "SELECT DISTINCT a.grp FROM src a JOIN other b ON a.id=b.id", row=3)
    assert len(rows) == 1
    # No witness is captured: another joined row must not lend its values.
    assert matcher.join_details(rows[0][0])["conditions"][0]["evaluated"] == "4 = 4"


def test_public_rowid_and_null_filter_keep_physical_identity(context):
    source = materialize(context, "named", "SELECT 100 AS rowid, NULL::INTEGER AS amount", source=True)
    data = materialize(context, "target", "SELECT rowid FROM named WHERE amount > 0")
    matcher = Matcher(context, context.db, data, source, 0)
    query, parameters, _ = matcher.match()
    assert not context.db.execute(query, parameters).fetchall()
    assert matcher.rejection()["result"] is None
    assert matcher.rejection()["evaluated"] == "NULL > 0"


def test_duplicate_pages_and_selected_row_control_the_continuation(services):
    store, projects, _, engine = services
    bundle = {
        "flow": {
            "nodes": [{"id": name} for name in ("source", "keys", "joined", "filtered")],
            "edges": [
                {
                    "id": "a",
                    "source": "source",
                    "source_handle": "result",
                    "target": "joined",
                    "target_handle": "source",
                },
                {
                    "id": "b",
                    "source": "keys",
                    "source_handle": "result",
                    "target": "joined",
                    "target_handle": "keys",
                },
                {
                    "id": "c",
                    "source": "joined",
                    "source_handle": "result",
                    "target": "filtered",
                    "target_handle": "source",
                },
            ],
        },
        "node_sql": {
            "nodes/source.sql": "-- @output result\nSELECT 1 AS id",
            "nodes/keys.sql": "-- @output result\nSELECT 1 AS id, range AS position FROM range(8)",
            "nodes/joined.sql": "-- @input source\n-- @input keys\n-- @output result\nSELECT s.id, k.position FROM {{ source }} s JOIN {{ keys }} k ON s.id=k.id ORDER BY k.position",
            "nodes/filtered.sql": "-- @input source\n-- @output result\nSELECT * FROM {{ source }} WHERE position >= 5",
        },
    }
    worktree = projects.create("Duplicated rows", bundle)["id"]
    assert join_run(store, engine.launch(worktree, "dev")["id"])["status"] == "success"
    source = engine.context(worktree, "dev").outputs["source"]["result"]
    result = trace(engine, worktree, "dev", source.id, 0)
    first, last = result["steps"]
    assert first["state"] == "duplicated" and first["total"] == 8
    assert len(first["rows"]) == 5 and first["next_offset"] == 5
    assert last["state"] == "discarded"
    next_page = trace(engine, worktree, "dev", source.id, 0, offsets={first["id"]: 5})
    assert [r["row"] for r in next_page["steps"][0]["rows"]] == [5, 6, 7]
    selected = trace(engine, worktree, "dev", source.id, 0, choices={first["id"]: 6})
    assert selected["steps"][0]["row"] == 6
    assert selected["steps"][1]["state"] == "kept"
    with pytest.raises(Problem, match="does not belong"):
        trace(engine, worktree, "dev", source.id, 0, choices={first["id"]: 99})
    engine.context(worktree, "dev").outputs["joined"]["result"].opaque_python = True
    unknown = trace(engine, worktree, "dev", source.id, 0)
    assert not unknown["complete"] and not unknown["stops"]
    assert [step["state"] for step in unknown["steps"]] == ["unknown", "unknown"]


@pytest.mark.parametrize(
    "query",
    [
        "WITH a AS (SELECT * FROM src) SELECT * FROM a",
        "SELECT id FROM src WHERE random()>0.5 LIMIT 1",
    ],
)
def test_unsupported_does_not_guess(context, query):
    with pytest.raises(Coverage):
        matched(context, query)


def test_northstar_orders_paths_and_no_source_replay(services, monkeypatch):
    store, projects, catalog, engine = services
    worktree = create_example(projects, catalog)["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success"
    context = engine.context(worktree, "dev")
    source = context.outputs["orders"]["result"]
    before = {key: d.count for key, d in context.datasets.items()}
    monkeypatch.setattr(engine, "launch", lambda *args: pytest.fail("Unexpected execution"))
    # Source queries must not be touched; captured source rows are sufficient.
    source.query = "SELECT * FROM read_csv('/missing.csv')"
    refunded = trace(engine, worktree, "dev", source.id, 8)
    steps = {e["node"]: e for e in reversed(refunded["steps"])}
    assert steps["validated"]["state"] == "discarded", refunded
    assert steps["validated"]["reason"]["evaluated"] == "'refunded' = 'paid'"
    assert steps["period"]["state"] == "grouped", refunded
    assert steps["period"]["other_rows"] == 119
    assert steps["net"]["state"] == steps["export"]["state"] == "unreached"
    paid = trace(engine, worktree, "dev", source.id, 1)
    steps = {e["node"]: e for e in reversed(paid["steps"])}
    assert steps["export"]["state"] == "written", paid
    assert paid["verdict"].startswith("Reaches ") and "Export revenue" in paid["verdict"].split(".")[0]
    assert steps["report::summary::metrics"]["other_rows"] == 26
    assert steps["report::summary::metrics"]["group"][0]["value"] == "South"
    assert all(
        steps[n]["state"] == "kept" for n in ("enriched", "validated", "net", "report::summary::eligible")
    )
    assert {key: d.count for key, d in context.datasets.items()} == before
    source.status = "stale"
    with pytest.raises(Problem, match="stale"):
        trace(engine, worktree, "dev", source.id, 1)


@pytest.mark.parametrize("mode", ["ALL", "ALL BY NAME"])
def test_append_impact_keeps_both_occurrences_when_an_input_is_reused(context, mode):
    _, rows, _ = matched(context, f"SELECT * FROM src UNION {mode} SELECT * FROM src", row=2)
    assert sorted(rows) == [(2,), (context.datasets["src"].count + 2,)]


def test_append_impact_uses_the_matching_branch_and_requires_the_recorded_boundary(context):
    left = materialize(context, "lhs", "SELECT 5 AS id", source=True)
    right = materialize(context, "rhs", "SELECT 5 AS id, 7 AS extra", source=True)
    out = materialize(context, "appended", "SELECT * FROM lhs UNION ALL BY NAME SELECT * FROM rhs")
    for parent, expected in ((left, 0), (right, 1)):
        matcher = Matcher(context, context.db, out, parent, 0)
        query, params, _ = matcher.match()
        assert context.db.execute(query, params).fetchall() == [(expected,)]
        assert matcher.join_details(expected) == {}
    out.append_boundary = None
    with pytest.raises(Coverage, match="boundary"):
        Matcher(context, context.db, out, right, 0)


def test_deduplicate_impact_distinguishes_tied_winners_and_discarded_occurrences(context):
    src = materialize(context, "tied", "SELECT 5 AS rowid, NULL::INT AS grp FROM range(2)", source=True)
    out = materialize(
        context,
        "winner",
        "SELECT * FROM tied QUALIFY ROW_NUMBER() OVER (PARTITION BY grp ORDER BY rowid) = 1",
    )
    hidden = next(iter(out.witnesses.values()))["column"]
    (winner,) = context.db.execute(f'SELECT "{hidden}" FROM winner_storage').fetchone()
    for row in range(2):
        matcher = Matcher(context, context.db, out, src, row)
        query, params, _ = matcher.match()
        assert context.db.execute(query, params).fetchall() == ([(0,)] if row == winner else [])
        if row != winner:
            reason = matcher.rejection()
            assert reason["kind"] == "qualify" and reason["result"] is False
            assert "ROW_NUMBER()" in reason["condition"] and "rowid" in reason["condition"]
    out.witnesses.clear()
    with pytest.raises(Coverage, match="winning row"):
        Matcher(context, context.db, out, src, winner)


def test_unmatched_right_row_reports_both_on_and_where(context):
    other = materialize(context, "other", "SELECT 9 AS id, 'absent' AS label", source=True)
    data = materialize(
        context, "joined", "SELECT a.id FROM src a LEFT JOIN other b ON a.id=b.id WHERE b.label IS NULL"
    )
    matcher = Matcher(context, context.db, data, other, 0)
    query, params, _ = matcher.match()
    assert context.db.execute(query, params).fetchall() == []
    reason = matcher.rejection()
    assert "ON" in reason["condition"] and "WHERE" in reason["condition"]
    assert {(c["dataset"], c["row"], c["column"]) for c in reason["cells"]} == {
        ("other", 0, "id"),
        ("other", 0, "label"),
    }


def test_residual_rejection_links_the_compared_occurrences(context):
    other = materialize(context, "other", "SELECT 1 AS id, 100 AS minimum", source=True)
    data = materialize(
        context, "joined", "SELECT b.id FROM src a LEFT JOIN other b ON a.id=b.id AND a.value>b.minimum"
    )
    matcher = Matcher(context, context.db, data, other, 0)
    query, params, _ = matcher.match()
    assert context.db.execute(query, params).fetchall() == []
    reason = matcher.rejection()
    assert "value > minimum" in reason["condition"]
    assert "1 matching comparison row" in reason["evaluated"]
    assert {(c["dataset"], c["row"], c["column"]) for c in reason["cells"]} == {
        ("other", 0, "id"),
        ("other", 0, "minimum"),
        ("src", 0, "id"),
        ("src", 0, "value"),
    }


def test_group_cutoff_counts_preceding_groups_before_limiting(context):
    matcher, rows, _ = matched(
        context, "SELECT grp, sum(value) AS t FROM src GROUP BY grp ORDER BY t DESC NULLS LAST LIMIT 1"
    )
    assert rows == []
    reason = matcher.rejection()
    assert "rank 2" in reason["evaluated"]
    assert {c["column"] for c in reason["cells"]} == {"grp", "value", "t"}


def test_expansion_and_scalar_page_preserve_occurrences(context):
    data = materialize(
        context, "lists", "SELECT i, l FROM (VALUES (7, []::INT[]),(7,NULL),(7,[5])) a(i,l)", source=True
    )
    out = materialize(context, "expanded", "SELECT generate_subscripts(l,1) AS idx FROM lists")
    for row in (0, 1):
        matcher = Matcher(context, context.db, out, data, row)
        query, params, _ = matcher.match()
        assert context.db.execute(query, params).fetchall() == []
        assert matcher.rejection()["cells"] == [
            {"dataset": "lists", "node": "lists", "port": "result", "row": row, "column": "l"}
        ]
    matcher, rows, _ = matched(context, "SELECT id FROM src ORDER BY id LIMIT (SELECT 2)", row=2)
    assert rows == []
    reason = matcher.rejection()
    assert "LIMIT 2" in reason["condition"] and "rank 3" in reason["evaluated"]


def test_page_and_where_can_discard_different_matches_of_one_occurrence(context):
    materialize(context, "other", "SELECT v FROM (VALUES (0), (1), (2)) t(v)", source=True)
    matcher, rows, _ = matched(
        context,
        "SELECT a.id,b.v FROM src a JOIN other b ON a.id>0 WHERE b.v>0 ORDER BY a.id,b.v LIMIT 1",
        row=2,
    )
    assert rows == []
    reason = matcher.rejection()
    assert "WHERE" in reason["condition"] and "LIMIT 1" in reason["condition"]
    assert "rank 5" in reason["evaluated"]
    assert {(c["dataset"], c["row"]) for c in reason["cells"]} == {
        ("src", 2),
        ("other", 0),
        ("other", 1),
        ("target", 0),
    }


def test_having_reason_ignores_the_window_filter_above_the_groups(context):
    out = materialize(
        context,
        "ranked",
        "SELECT category, sum(value) AS t FROM src GROUP BY category "
        "HAVING sum(value) > 25 QUALIFY row_number() OVER (ORDER BY sum(value)) > 1",
    )
    matcher = Matcher(context, context.db, out, context.datasets["src"], 2)
    query, params, metadata = matcher.match()
    assert context.db.execute(query, params).fetchall() == []
    assert (metadata["reason"]["kind"], metadata["reason"]["evaluated"]) == ("having", "20 > 25")


@pytest.mark.parametrize(
    ("query", "ranks"),
    [
        ("SELECT id FROM coll ORDER BY s, id LIMIT 2", {1: "3", 3: "4", 4: "5"}),
        ("SELECT s, count(*) AS n FROM coll GROUP BY s ORDER BY s LIMIT 1", {0: "2", 1: "2", 3: "3"}),
        ("SELECT id FROM coll ORDER BY s DESC NULLS FIRST, id LIMIT 1", {0: "3", 2: "5", 3: "2"}),
    ],
)
def test_page_rank_follows_a_declared_collation(context, query, ranks):
    values = "(1,'b'),(2,'B'),(3,'a'),(4,'C'),(5,NULL)"
    coll = materialize(
        context,
        "coll",
        f"SELECT id, s::VARCHAR COLLATE NOCASE AS s FROM (VALUES {values}) t(id, s)",
        source=True,
    )
    out = materialize(context, "paged", query)
    for row, rank in ranks.items():
        matcher = Matcher(context, context.db, out, coll, row)
        query, params, _ = matcher.match()
        assert context.db.execute(query, params).fetchall() == []
        assert f"rank {rank}." in matcher.rejection()["evaluated"]


def impact_pipeline(services, tmp_path):
    """A traced source and the context holding its result."""
    worktree, _, _ = pipeline(services, tmp_path, "SELECT id, value * 2 AS twice FROM {{ source }};")
    context = services[3].context(worktree, "dev")
    return worktree, context, context.outputs["source"]["result"]


def test_a_long_impact_stops_after_the_lineage_timeout(services, tmp_path, monkeypatch):
    monkeypatch.setattr("duckpad.execution.samples.LINEAGE_TIMEOUT", 0.5, raising=False)
    worktree, context, source = impact_pipeline(services, tmp_path)
    monkeypatch.setattr(Matcher, "match", lambda self: self.cursor.execute(ENDLESS).fetchall())
    outcome = {}

    def run():
        try:
            trace(services[3], worktree, "dev", source.id, 0)
        except Problem as error:
            outcome["status"] = error.status

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(30)
    stopped = not thread.is_alive()
    while thread.is_alive():
        cancel_lineage(context)
        thread.join(0.25)
    assert stopped
    assert outcome == {"status": 422}


def test_a_recalculation_that_stops_an_impact_says_so(services, tmp_path, monkeypatch):
    worktree, context, source = impact_pipeline(services, tmp_path)

    def match(self):
        # A recalculation of a node downstream of the traced one stops the trace.
        cancel_lineage(context)
        raise duckdb.InterruptException("Interrupted")

    monkeypatch.setattr(Matcher, "match", match)
    with pytest.raises(Problem) as raised:
        trace(services[3], worktree, "dev", source.id, 0)
    assert raised.value.status == 409
    assert "Lineage interrupted by recalculation" in str(raised.value)


@pytest.mark.parametrize("error", [TypeError("An internal error"), Problem("Row not found", 404)])
def test_every_failure_of_a_replaced_impact_answers_409(services, tmp_path, monkeypatch, error):
    worktree, context, source = impact_pipeline(services, tmp_path)

    def match(self):
        # A rerun replaced the traced result meanwhile.
        context.datasets.pop(source.id)
        raise error

    monkeypatch.setattr(Matcher, "match", match)
    with pytest.raises(Problem) as raised:
        trace(services[3], worktree, "dev", source.id, 0)
    assert raised.value.status == 409


def test_an_internal_error_stops_only_its_impact_step(services, tmp_path, monkeypatch, caplog):
    worktree, _, source = impact_pipeline(services, tmp_path)

    def match(self):
        raise TypeError("An internal error")

    monkeypatch.setattr(Matcher, "match", match)
    with caplog.at_level(logging.WARNING):
        result = trace(services[3], worktree, "dev", source.id, 0)
    assert [step["state"] for step in result["steps"]] == ["unknown"]
    assert not result["complete"]
    assert result["coverage_category"] == result["steps"][0]["coverage_category"] == "internal_error"
    assert any(record.levelno == logging.WARNING and record.exc_info for record in caplog.records)
