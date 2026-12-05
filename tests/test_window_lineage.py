"""SQL window lineage through the public origin, impact and column APIs."""

import pytest
from test_reshape_lineage import column_refs, run_query

from duckpad.lineage import Lineage
from duckpad.row_impact import trace

SOURCE = """SELECT * FROM (VALUES
    (1,'A',4,10),(2,'a',4,NULL),(3,'a',7,20),(4,NULL,6,30),(5,NULL,6,30)
) t(seq,grp,score,amount)"""


def origin(engine, worktree, output, row, column):
    result = Lineage(engine).explain(worktree, "dev", output.id, row, column, page_size=100)
    assert result["complete"], (result["warnings"], output.witnesses)
    assert result["total"] == len(result["contributions"])
    return {(c["row"], c["column"]) for c in result["contributions"]}, result


@pytest.mark.parametrize(
    ("function", "clause", "selection"),
    [
        (
            "rank() OVER w",
            "WINDOW w AS (PARTITION BY lower(s.grp) ORDER BY s.score) QUALIFY pos < 3",
            {"grp", "score"},
        ),
        (
            "dense_rank() OVER (PARTITION BY lower(s.grp) ORDER BY s.score)",
            "QUALIFY pos BETWEEN 1 AND 1",
            {"grp", "score"},
        ),
        ("row_number() OVER (PARTITION BY s.seq)", "QUALIFY pos = 1", {"seq"}),
        ("rank() OVER ()", "QUALIFY pos = 1", set()),
    ],
)
def test_rank_predicates_and_named_windows(services, function, clause, selection):
    query = f"SELECT seq AS original, {function} AS pos FROM {{{{ sales }}}} s {clause} ORDER BY original"
    worktree, engine, _, data, output, rows = run_query(services, query, SOURCE)
    refs, conditions = column_refs(engine, worktree, "original")
    assert refs == {"seq"} and selection <= conditions
    rank_refs, rank_conditions = column_refs(engine, worktree, "pos")
    assert rank_refs == set() and selection <= rank_conditions
    for i, (seq, _) in enumerate(rows):
        cells, result = origin(engine, worktree, output, i, "original")
        assert cells == {(seq - 1, "seq")} and "QUALIFY" not in result["calculation"]["formula"]
        assert result["calculation"]["selection"]
        cells, _ = origin(engine, worktree, output, i, "pos")
        if "score" in selection:
            peers = range(3) if seq <= 3 else range(3, 5)
            assert cells == {(j, "score") for j in peers}
    for i in range(5):
        impact = trace(engine, worktree, "dev", data.id, i)
        assert impact["complete"], impact
        assert [r["row"] for r in impact["steps"][0].get("rows", [])] == [
            j for j, (seq, _) in enumerate(rows) if seq == i + 1
        ]


def test_qualify_input_shadows_output_alias(services):
    worktree, engine, _, _, output, rows = run_query(
        services, "SELECT seq, rank() OVER (ORDER BY seq) AS score FROM {{ sales }} QUALIFY score=7", SOURCE
    )
    assert rows == [(3, 3)]
    assert column_refs(engine, worktree, "seq")[1] == {"score"}
    assert origin(engine, worktree, output, 0, "seq")[0] == {(2, "seq")}


@pytest.mark.parametrize(
    "inputs",
    ["{{ sales }} a JOIN {{ sales }} b USING (seq)", "(SELECT * FROM {{ sales }}) a"],
)
def test_qualify_name_without_a_single_known_input_keeps_native_rows(services, inputs):
    # The alias must not stand in for the USING key or an unexpanded star column.
    query = f"SELECT a.amount AS seq, a.seq AS s2 FROM {inputs} QUALIFY seq > 2 AND row_number() OVER () > 0"
    _, _, _, _, _, rows = run_query(services, query, SOURCE)
    assert sorted(s2 for _, s2 in rows) == [3, 4, 5]


def test_unordered_ties_keep_the_materialized_occurrence(services):
    query = "SELECT amount FROM {{ sales }} QUALIFY row_number() OVER (PARTITION BY score)=1"
    worktree, engine, _, data, output, rows = run_query(
        services, query, "SELECT * FROM (VALUES (7,9),(7,9)) t(score,amount)"
    )
    assert rows == [(9,)]
    cells, _ = origin(engine, worktree, output, 0, "amount")
    assert len(cells) == 1
    winner, col = cells.pop()
    assert col == "amount" and winner in (0, 1)
    for i in range(2):
        result = trace(engine, worktree, "dev", data.id, i)
        assert result["complete"] and result["steps"][0]["state"] == ("kept" if i == winner else "discarded")
    output.witnesses.clear()
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "amount")
    assert not result["complete"] and "Several input occurrences" in result["warnings"][0]


@pytest.mark.parametrize(
    ("function", "expected"),
    [
        ("lag(amount,1,-1 IGNORE NULLS)", [None, 0, 0, None, 3]),
        ("lead(amount IGNORE NULLS)", [2, 2, None, 4, None]),
        ("first_value(amount IGNORE NULLS)", [0, 0, 0, 3, 3]),
        ("nth_value(amount,2 IGNORE NULLS)", [None, None, 2, None, 4]),
        ("last_value(amount IGNORE NULLS)", [0, 0, 2, 3, 4]),
        ("lag(amount)", [None, 0, 1, None, 3]),
    ],
)
def test_navigation_occurrence_matrix(services, function, expected):
    query = f"""SELECT seq, {function} OVER w AS chosen FROM {{{{ sales }}}}
        WINDOW base AS (PARTITION BY lower(grp)), w AS (base ORDER BY seq) ORDER BY seq"""
    worktree, engine, _, data, output, rows = run_query(services, query, SOURCE)
    assert column_refs(engine, worktree, "chosen") == ({"amount"}, {"grp", "seq"})
    for i, (seq, _) in enumerate(rows):
        cells, _ = origin(engine, worktree, output, i, "chosen")
        selected = expected[seq - 1]
        assert cells == (set() if selected is None else {(selected, "amount")})
        impact = trace(engine, worktree, "dev", data.id, seq - 1)
        assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [i]


def test_joined_window_arguments_keep_the_paired_rows(services):
    query = """SELECT a.seq AS lhs, b.seq AS rhs,
        sum(a.amount + b.score) FILTER (WHERE a.seq <> b.seq) OVER w AS total,
        lag(a.amount + b.score IGNORE NULLS) OVER w AS previous
        FROM {{ sales }} a JOIN {{ sales }} b ON a.score=b.score
        WINDOW w AS (PARTITION BY a.score ORDER BY a.seq,b.seq ROWS UNBOUNDED PRECEDING)
        ORDER BY lhs,rhs"""
    worktree, engine, _, data, output, rows = run_query(services, query, SOURCE)
    assert column_refs(engine, worktree, "total")[0] == {"amount", "score"}
    # Four pairs in the first partition. Only (1,2) passes the filter with a non-null sum.
    i = next(i for i, row in enumerate(rows) if row[:2] == (2, 2))
    assert origin(engine, worktree, output, i, "total")[0] == {(0, "amount"), (1, "score")}
    assert origin(engine, worktree, output, i, "previous")[0] == {(0, "amount"), (1, "score")}
    for i in range(5):
        impact = trace(engine, worktree, "dev", data.id, i)
        assert impact["complete"] and {r["row"] for r in impact["steps"][0]["rows"]} == {
            j for j, r in enumerate(rows) if i + 1 in r[:2]
        }


def test_tied_rows_frame_retains_native_position(services):
    worktree, engine, _, _, output, rows = run_query(
        services,
        "SELECT seq, list(seq) OVER w AS members, sum(score) OVER w AS total FROM {{ sales }} WINDOW w AS (ORDER BY score ROWS 1 PRECEDING)",
        SOURCE,
    )
    for i, (_, members, _) in enumerate(rows):
        assert origin(engine, worktree, output, i, "total")[0] == {(seq - 1, "score") for seq in members}
    witness = next(iter(output.witnesses.values()))
    witness.pop("frame_orders")
    explanation = Lineage(engine).explain(worktree, "dev", output.id, 0, "total")
    assert not explanation["complete"] and "Tied rows" in explanation["warnings"][0]


@pytest.mark.parametrize("tie", [True, False])
def test_navigation_pairs_or_proves_the_order(services, tie):
    source = f"SELECT * FROM (VALUES (1,1,1,5),(2,1,2,NULL),(3,1,{2 if tie else 3},8),(4,2,1,5)) t(seq,g,k,v)"
    query = "SELECT seq,k,first_value(v IGNORE NULLS) OVER w AS first, lag(v IGNORE NULLS) OVER w AS prior FROM {{ sales }} WINDOW w AS (PARTITION BY g ORDER BY k) ORDER BY seq"
    worktree, engine, _, _, output, rows = run_query(services, query, source)
    (witness,) = output.witnesses.values()
    assert len(witness["navigation" if tie else "ordered_navigation"]) == 2
    for i, (seq, _, first, prior) in enumerate(rows):
        assert first == 5
        assert origin(engine, worktree, output, i, "first")[0] == {((3 if seq == 4 else 0), "v")}
        cells = origin(engine, worktree, output, i, "prior")[0]
        if prior is None:
            assert not cells
        else:
            assert cells == {({5: 0, 8: 2}[prior], "v")}


def test_tied_navigation_identifies_the_actual_source_even_for_equal_values(services):
    query = """SELECT lower(grp) AS group_key, seq,
        first_value(amount) OVER w AS chosen, first_value(seq) OVER w AS chosen_seq
        FROM {{ sales }} WINDOW w AS (PARTITION BY group_key ORDER BY score)"""
    source = "SELECT * FROM (VALUES (1,'A',4,5),(2,'a',4,5),(3,'a',7,8)) t(seq,grp,score,amount)"
    worktree, engine, _, _, output, rows = run_query(services, query, source)
    for i, (_, _, value, seq) in enumerate(rows):
        assert seq in (1, 2) and value == 5
        assert origin(engine, worktree, output, i, "chosen")[0] == {(seq - 1, "amount")}
    for witness in output.witnesses.values():
        witness.pop("navigation")
    response = Lineage(engine).explain(worktree, "dev", output.id, 0, "chosen")
    assert not response["complete"] and "captured neighboring row" in response["warnings"][0]


@pytest.mark.parametrize(
    ("formula", "members"),
    [
        ("list(v ORDER BY id DESC) OVER ()", [4, 3, 2, 1, 0]),
        ("string_agg(s, ',' ORDER BY id DESC) OVER ()", [4, 2, 1, 0]),
        ("median(v) OVER ()", [1, 2]),
        ("quantile_cont(v,0.75) OVER ()", [1, 2, 4]),
        ("quantile_disc(v,0.5) OVER (ORDER BY id ROWS 2 PRECEDING)", [2]),
        ("first(v ORDER BY id DESC) OVER ()", [4]),
        ("arg_max(v,id) OVER ()", [4]),
        ("mode(v) OVER ()", [1, 2]),
        ("covar_pop(DISTINCT id,v) OVER ()", [0, 1, 2, 4]),
    ],
)
def test_shared_window_aggregate_rule(services, formula, members):
    source = "SELECT * FROM (VALUES (1,1,'a'),(2,3,'b'),(3,3,'b'),(4,NULL,NULL),(5,9,'e')) t(id,v,s)"
    worktree, engine, _, _, output, _ = run_query(
        services, f"SELECT id,{formula} AS v FROM {{{{ sales }}}} ORDER BY id", source
    )
    cells, result = origin(engine, worktree, output, 4, "v")
    if formula.startswith("first"):
        assert column_refs(engine, worktree, "v") == ({"v"}, {"id"})
    if formula.startswith(("list", "string")):
        assert [c["row"] for c in result["contributions"]] == members
    else:
        columns = ["id", "v"] if "covar" in formula else ["v"]
        assert cells == {(i, c) for i in members for c in columns}


def test_fill_endpoints_and_nonranking_qualify(services):
    source = "SELECT * FROM (VALUES (1,NULL),(2,10),(3,NULL),(4,30),(5,NULL)) t(id,v)"
    worktree, engine, _, _, out, _ = run_query(
        services,
        "SELECT id,fill(v) OVER(ORDER BY id) AS filled FROM {{ sales }} QUALIFY sum(v) OVER ()>0 ORDER BY id",
        source,
    )
    for i, members in enumerate(([1, 3], [1], [1, 3], [3], [1, 3])):
        cells, result = origin(engine, worktree, out, i, "filled")
        assert cells == {(j, "v") for j in members}
        assert {(c["row"], c["column"]) for c in result["context"]} >= {(j, "v") for j in range(5)}


def test_row_dependent_navigation_and_nested_ties(services):
    query = "SELECT seq, lag(amount,seq-1,score) OVER(ORDER BY seq) AS chosen, amount - lag(amount) OVER(ORDER BY score) AS delta FROM {{ sales }} ORDER BY seq"
    worktree, engine, _, _, out, _ = run_query(services, query, SOURCE)
    for i in range(5):
        assert origin(engine, worktree, out, i, "chosen")[0] == {(0, "amount")}
        origin(engine, worktree, out, i, "delta")


def test_long_window_pages_follow_aggregate_order(services):
    query = "SELECT list(id ORDER BY id DESC) OVER () AS members FROM {{ sales }} LIMIT 1"
    worktree, engine, _, _, out, _ = run_query(services, query, "SELECT i AS id FROM range(513) t(i)")
    lineage = Lineage(engine)
    for offset in (0, 5, 510):
        result = lineage.explain(worktree, "dev", out.id, 0, "members", offset=offset)
        assert result["total"] == result["value_length"] == 513
        assert [c["value"] for c in result["contributions"]] == list(range(512, -1, -1))[offset : offset + 5]
        if not offset:
            assert result["first_inputs"] == result["contributions"][:1]


def test_navigation_reads_default_from_current_row(services):
    query = "SELECT seq,lag(amount,score,seq) OVER (ORDER BY seq) AS v FROM {{ sales }} ORDER BY seq"
    worktree, engine, _, _, out, rows = run_query(services, query, SOURCE)
    assert column_refs(engine, worktree, "v") == ({"amount", "seq"}, {"seq", "score"})
    for i, (_, value) in enumerate(rows):
        assert value == i + 1
        assert origin(engine, worktree, out, i, "v")[0] == {(i, "seq")}


def test_filtered_peer_frame_checks_which_positions_survive(services):
    query = "SELECT seq,sum(score) OVER (ORDER BY score ROWS CURRENT ROW) AS v FROM {{ sales }} QUALIFY seq=2"
    worktree, engine, _, _, out, _ = run_query(services, query, SOURCE)
    assert origin(engine, worktree, out, 0, "v")[0] == {(1, "score")}
