"""Nested SQL fixtures compare native DuckDB, value origins, row impact and static columns."""

import pytest
from test_set_lineage import run_set, source_cells

from duckpad.column_analysis import Incomplete, analyze
from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import qi

INPUTS = {
    "lhs": "SELECT * FROM (VALUES (1,7),(2,7),(3,NULL),(4,9)) t(id,k)",
    "rhs": "SELECT * FROM (VALUES (7,2),(7,3),(NULL,4),(8,6)) t(k,v)",
}
SCHEMA = {"lhs": {"id": "INTEGER", "k": "INTEGER"}, "rhs": {"k": "INTEGER", "v": "INTEGER"}}
ALL = [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("case", "query", "left", "right", "value_input"),
    [
        ("cte", "WITH c AS (SELECT id,k FROM lhs a) SELECT k AS v FROM c ORDER BY id", ALL, [], "lhs"),
        ("derived", "SELECT k AS v FROM (SELECT id,k FROM lhs a) c ORDER BY id", ALL, [], "lhs"),
        (
            "recursive",
            "WITH RECURSIVE c(id,v,n) AS (SELECT id,k,0 FROM lhs a UNION ALL "
            "SELECT id,v,n+1 FROM c WHERE n<2) SELECT v FROM c ORDER BY id,n",
            [i for i in ALL for _ in range(3)],
            [],
            "lhs",
        ),
        (
            "in",
            "SELECT k AS v FROM lhs a WHERE a.k IN (SELECT k FROM rhs b) ORDER BY id",
            [0, 1],
            [[0, 1], [0, 1]],
            "lhs",
        ),
        (
            "exists",
            "SELECT k AS v FROM lhs a WHERE EXISTS (SELECT 1 FROM rhs b WHERE b.k=a.k) ORDER BY id",
            [0, 1],
            [[0, 1], [0, 1]],
            "lhs",
        ),
        ("scalar", "SELECT (SELECT sum(b.v) FROM rhs b) AS v FROM lhs a ORDER BY id", ALL, [ALL] * 4, "rhs"),
        (
            "correlated",
            "SELECT (SELECT sum(b.v) FROM rhs b WHERE b.k=a.k) AS v FROM lhs a ORDER BY id",
            ALL,
            [[0, 1], [0, 1], [], []],
            "rhs",
        ),
    ],
)
def test_subquery_matrix(services, case, query, left, right, value_input):
    inputs = INPUTS if right else {"lhs": INPUTS["lhs"]}
    worktree, engine, context, data = run_set(services, inputs, query + " ")
    output = data["result"]
    db = context.db
    for name in inputs:
        db.execute(f"CREATE VIEW {name} AS SELECT * FROM {qi(data[name].table)}")
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in db.execute("DESCRIBE " + query).fetchall()
    ]
    assert (
        db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == db.execute(query).fetchall()
    )
    assert output.set_query
    (definition,) = analyze(query, {k: SCHEMA[k] for k in inputs})
    field = "k" if value_input == "lhs" else "v"
    assert definition["refs"] == [(value_input, field)]
    if case in {"in", "exists", "correlated"}:
        assert {(n, "k") for n in inputs} <= {ref for s in definition["selection"] for ref in s["refs"]}
    for row, origin in enumerate(left):
        expected = [origin] if value_input == "lhs" else right[row]
        assert source_cells(engine, worktree, context, output, row, "v") == {
            (value_input, index, field) for index in expected
        }
        if case in {"in", "exists"}:
            explained = Lineage(engine).explain(worktree, "dev", output.id, row, "v")
            assert any(c["port"] == "membership" for c in explained["context"])
    for name in inputs:
        for i in range(data[name].count):
            result = trace(engine, worktree, "dev", data[name].id, i, page_size=100)
            assert result["complete"], result
            (step,) = result["steps"]
            expected = (
                [j for j, index in enumerate(left) if index == i]
                if name == "lhs"
                else [j for j, indices in enumerate(right) if i in indices]
            )
            assert [r["row"] for r in step.get("rows", [])] == expected


def test_unretained_correlation_keeps_native_values_and_reports_coverage(services):
    query = "SELECT (SELECT sum(b.v) FROM rhs b WHERE b.k<a.k) AS v FROM lhs a ORDER BY id"
    worktree, engine, context, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM rhs ", f"FROM {qi(data['rhs'].table)} ").replace(
        "FROM lhs ", f"FROM {qi(data['lhs'].table)} "
    )
    assert (
        context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == context.db.execute(native).fetchall()
    )
    assert analyze(query, SCHEMA)[0]["refs"] == [("rhs", "v")]
    origin = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert not origin["complete"] and "subquery" in str(origin["warnings"])
    assert not trace(engine, worktree, "dev", data["rhs"].id, 0)["complete"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT id, ARRAY(SELECT b.v FROM rhs b WHERE b.k=a.k ORDER BY b.v) AS v FROM lhs a ORDER BY id",
        "SELECT id, ARRAY(SELECT v FROM rhs ORDER BY v) AS v FROM lhs a ORDER BY id",
    ],
)
def test_array_subquery_reports_its_subquery_coverage(services, query):
    # ARRAY(SELECT ...) holds its query without a subquery node.
    worktree, engine, context, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM rhs", f"FROM {qi(data['rhs'].table)}").replace(
        "FROM lhs ", f"FROM {qi(data['lhs'].table)} "
    )
    assert (
        context.db.execute(f"SELECT id, v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == context.db.execute(native).fetchall()
    )
    origin = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert not origin["complete"]
    assert origin["warnings"] == [
        "This subquery has no captured mapping between its inner and outer occurrences."
    ]
    assert not trace(engine, worktree, "dev", data["rhs"].id, 0)["complete"]
    assert not engine.column_lineage.describe(worktree, "dev", "result", "result", "v")["complete"]


@pytest.mark.parametrize(
    ("aggregate", "unmatched"),
    [
        ("count(v)", 0),
        ("approx_count_distinct(v)", 0),
        ("regr_count(v, v)", 0),
        ("count_if(v > 2)", None),
        ("sum(v)", None),
    ],
)
def test_unmatched_correlated_aggregate_reads_its_empty_input_value(services, aggregate, unmatched):
    query = f"SELECT id, (SELECT {aggregate} FROM rhs b WHERE b.k=a.k) AS v FROM lhs a ORDER BY id "
    _, _, context, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM rhs ", f"FROM {qi(data['rhs'].table)} ").replace(
        "FROM lhs ", f"FROM {qi(data['lhs'].table)} "
    )
    expected = context.db.execute(native).fetchall()
    assert [row[1] for row in expected[2:]] == [unmatched, unmatched]
    assert (
        context.db.execute(f"SELECT id, v FROM {qi(output.relation)} ORDER BY rowid").fetchall() == expected
    )
    assert output.set_query


@pytest.mark.parametrize(
    ("query", "rows"),
    [
        ("SELECT id, k FROM lhs a WHERE a.k IN (SELECT 7) ORDER BY id", [0, 1]),
        ("SELECT id, k FROM lhs a WHERE a.k < (SELECT 9) ORDER BY id", [0, 1]),
        ("SELECT id, k FROM lhs a WHERE EXISTS (SELECT 1) ORDER BY id", ALL),
        ("SELECT id, (SELECT a.k + 1) AS k FROM lhs a ORDER BY id", ALL),
        ("SELECT id, k, ARRAY(SELECT 7) AS seven FROM lhs a ORDER BY id", ALL),
    ],
)
def test_constant_subqueries_keep_their_direct_lineage(services, query, rows):
    worktree, engine, context, data = run_set(services, {"lhs": INPUTS["lhs"]}, query)
    output = data["result"]
    assert output.count == len(rows)
    for row, origin in enumerate(rows):
        assert source_cells(engine, worktree, context, output, row, "k") == {("lhs", origin, "k")}
    if "EXISTS" in query:
        result = trace(engine, worktree, "dev", data["lhs"].id, 0)
        assert result["complete"]
        assert [r["row"] for r in result["steps"][0]["rows"]] == [0]


def test_correlated_lookup_through_a_renamed_cte(services):
    query = (
        "WITH prices(code,amount) AS (SELECT k,v FROM rhs b WHERE v<>3) "
        "SELECT (SELECT amount FROM prices p WHERE p.code=a.k) AS v FROM lhs a ORDER BY id"
    )
    worktree, engine, context, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM rhs ", f"FROM {qi(data['rhs'].table)} ").replace(
        "FROM lhs ", f"FROM {qi(data['lhs'].table)} "
    )
    assert (
        context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == context.db.execute(native).fetchall()
    )
    assert output.set_query
    assert analyze(query, SCHEMA)[0]["refs"] == [("rhs", "v")]
    for row in range(4):
        assert source_cells(engine, worktree, context, output, row, "v") == (
            {("rhs", 0, "v")} if row < 2 else set()
        )
    for row in range(2):
        result = trace(engine, worktree, "dev", data["rhs"].id, row)
        assert result["complete"]
        assert [r["row"] for r in result["steps"][0].get("rows", [])] == ([0, 1] if row == 0 else [])


def test_recursive_columns_reach_across_iterations():
    query = (
        "WITH RECURSIVE t(x,y,z,n) AS (SELECT id,k,0,0 FROM lhs "
        "UNION ALL SELECT y,z,x,n+1 FROM t WHERE n<4) SELECT z FROM t"
    )
    (definition,) = analyze(query, SCHEMA)
    assert set(definition["refs"]) == {("lhs", "id"), ("lhs", "k")}
    assert "rec_step_" not in definition["expression"]


def test_recursive_iterations_carry_the_cte_names_without_renaming_stages(services):
    query = (
        "WITH RECURSIVE c(id,v,n) AS (SELECT id,k,0 FROM lhs a UNION ALL "
        "SELECT id,v,n+1 FROM c WHERE n<2) SELECT v FROM c ORDER BY id,n "
    )
    _, _, context, _ = run_set(services, {"lhs": INPUTS["lhs"]}, query)
    stages = [d for d in context.datasets.values() if d.id.startswith("set_stage_")]
    assert [d.port for d in stages] == ["c seed", "c iteration 1", "c iteration 2", "c iteration 3", "c"]
    assert all([c["name"] for c in d.columns] == ["id", "v", "n"] for d in stages)


def test_recursive_seed_filter_on_its_own_alias_keeps_native_rows(services):
    # DuckDB binds x in WHERE to the seed's alias for k. Naming the seed's
    # outputs after the CTE columns in place would bind it to id instead.
    query = (
        "WITH RECURSIVE c(x,y) AS (SELECT id AS y,k AS x FROM lhs a WHERE x>7 UNION ALL "
        "SELECT y,x FROM c WHERE x<0) SELECT x AS v FROM c ORDER BY v "
    )
    _, _, context, data = run_set(services, {"lhs": INPUTS["lhs"]}, query)
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ")
    assert context.db.execute(native).fetchall() == [(4,)]
    assert context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall() == [(4,)]
    assert output.set_query


def test_recursive_distinct_keeps_native_rows_with_a_readable_limit(services):
    inputs = {"lhs": INPUTS["lhs"]}
    query = "WITH RECURSIVE c(v) AS (SELECT k FROM lhs a UNION SELECT v FROM c) SELECT v FROM c ORDER BY v"
    worktree, engine, context, data = run_set(services, inputs, query)
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ")
    assert (
        context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == context.db.execute(native).fetchall()
    )
    with pytest.raises(Incomplete):
        analyze(query, SCHEMA)
    origin = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert not origin["complete"] and "recursive" in str(origin["warnings"]).lower()
    assert not trace(engine, worktree, "dev", data["lhs"].id, 0)["complete"]


def test_tied_scalar_limit_follows_the_retained_occurrence(services):
    query = "SELECT (SELECT k FROM rhs b ORDER BY v%2,k LIMIT 1) AS v FROM lhs a"
    inputs = {"lhs": INPUTS["lhs"], "rhs": "SELECT * FROM (VALUES (7,2),(7,4)) t(k,v)"}
    worktree, engine, context, data = run_set(services, inputs, query)
    output = data["result"]
    native = query.replace("FROM rhs ", f"FROM {qi(data['rhs'].table)} ").replace(
        "FROM lhs ", f"FROM {qi(data['lhs'].table)} "
    )
    assert (
        context.db.execute(f"SELECT v FROM {qi(output.relation)}").fetchall()
        == context.db.execute(native).fetchall()
    )
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert result["value"] == 7 and result["complete"]
    cells = source_cells(engine, worktree, context, output, 0, "v")
    assert len(cells) == 1
    ((node, winner, column),) = cells
    assert (node, column) == ("rhs", "k")
    for row in range(2):
        result = trace(engine, worktree, "dev", data["rhs"].id, row)
        assert result["complete"]
        assert result["steps"][0].get("total", 0) == (output.count if row == winner else 0)
    assert analyze(query, SCHEMA)[0]["refs"] == [("rhs", "k")]


@pytest.mark.parametrize(
    ("query", "stage_rows"),
    [
        # The input column rn must not capture the pushed filter.
        (
            "WITH c AS (SELECT id, k, row_number() OVER (PARTITION BY k ORDER BY id DESC) AS rn FROM lhs ) "
            "SELECT id, k FROM c WHERE rn = 1 ORDER BY id",
            3,
        ),
        (
            "SELECT d.id, d.k FROM (SELECT id, k, rank() OVER (PARTITION BY k ORDER BY id) AS r FROM lhs ) d "
            "WHERE d.r <= 1 AND d.id > 1 ORDER BY id",
            3,
        ),
        # A second reference, a LIMIT or a navigation window keep the unfiltered stage.
        (
            "WITH c AS (SELECT id, k, row_number() OVER (PARTITION BY k ORDER BY id) AS r FROM lhs ) "
            "SELECT id, k FROM c WHERE r = 1 AND id IN (SELECT id FROM c WHERE r = 1) ORDER BY id",
            None,
        ),
        (
            "SELECT id, k FROM (SELECT id, k, row_number() OVER (PARTITION BY k ORDER BY id) AS r FROM lhs "
            "ORDER BY id LIMIT 3) d WHERE r = 1 ORDER BY id",
            3,
        ),
        (
            "WITH c AS (SELECT id, k, k - lag(k) OVER (ORDER BY id) AS r FROM lhs ) "
            "SELECT id, k FROM c WHERE r = 0 ORDER BY id",
            4,
        ),
    ],
)
def test_ranking_filter_runs_as_qualify_of_its_stage(services, query, stage_rows):
    lhs = "SELECT * FROM (VALUES (1,7,5),(2,7,6),(3,NULL,7),(4,9,8)) t(id,k,rn)"
    worktree, engine, context, data = run_set(services, {"lhs": lhs}, query)
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ")
    expected = context.db.execute(native).fetchall()
    assert (
        context.db.execute(f"SELECT id, k FROM {qi(output.relation)} ORDER BY rowid").fetchall() == expected
    )
    if stage_rows is None:
        return
    assert output.set_query
    (stage,) = [d for d in context.datasets.values() if d.id.startswith("set_stage_")]
    assert stage.count == stage_rows
    for row, (id_, _) in enumerate(expected):
        assert source_cells(engine, worktree, context, output, row, "id") == {("lhs", id_ - 1, "id")}
    for i in range(4):
        result = trace(engine, worktree, "dev", data["lhs"].id, i, page_size=100)
        assert result["complete"], result
        kept = [row for row, (id_, _) in enumerate(expected) if id_ - 1 == i]
        assert [r["row"] for r in result["steps"][0].get("rows", [])] == kept


def test_cte_filter_is_not_blamed_when_the_outer_query_also_reads_its_input(services):
    query = "WITH c AS (SELECT id FROM lhs WHERE k > 7) SELECT s.id FROM lhs s LEFT JOIN c ON s.id = c.id WHERE s.id > 2"
    worktree, engine, _, data = run_set(services, {"lhs": INPUTS["lhs"]}, query)
    # Row 0 fails both WHEREs, but the outer one alone discards it from the result.
    reason = trace(engine, worktree, "dev", data["lhs"].id, 0)["steps"][0]["reason"]
    assert "k > 7" not in reason["condition"]
