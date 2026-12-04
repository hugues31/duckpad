"""Nested SQL fixtures compare native DuckDB, value origins, row impact and static columns."""

import pytest
from test_set_lineage import run_set, source_cells

from duckpad.column_analysis import analyze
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


def test_non_equality_correlation_traces_matching_occurrences(services):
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
    assert origin["complete"] and not origin["contributions"]
    assert source_cells(engine, worktree, context, output, 3, "v") == {("rhs", row, "v") for row in (0, 1, 3)}
    impact = trace(engine, worktree, "dev", data["rhs"].id, 0)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [3]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT id, ARRAY(SELECT b.v FROM rhs b WHERE b.k=a.k ORDER BY b.v) AS v FROM lhs a ORDER BY id",
        "SELECT id, ARRAY(SELECT v FROM rhs ORDER BY v) AS v FROM lhs a ORDER BY id",
    ],
)
def test_array_subquery_traces_elements_in_list_order(services, query):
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
    assert origin["complete"]
    expected = [0, 1] if "WHERE" in query else ALL
    assert [r["row"] for r in origin["contributions"]] == expected
    assert [r["value"] for r in origin["contributions"]] == origin["value"]
    impact = trace(engine, worktree, "dev", data["rhs"].id, 0)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == expected
    assert engine.column_lineage.describe(worktree, "dev", "result", "result", "v")["complete"]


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
    # The empty fourth iteration ends the recursion and is not retained.
    assert [d.port for d in stages] == ["c seed", "c iteration 1", "c iteration 2", "c"]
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


def test_recursive_distinct_identity_keeps_the_seed_group(services):
    inputs = {"lhs": INPUTS["lhs"]}
    query = "WITH RECURSIVE c(v) AS (SELECT k FROM lhs a UNION SELECT v FROM c) SELECT v FROM c ORDER BY v"
    worktree, engine, context, data = run_set(services, inputs, query)
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ")
    assert (
        context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == context.db.execute(native).fetchall()
    )
    assert analyze(query, SCHEMA)[0]["refs"] == [("lhs", "k")]
    origin = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert origin["complete"]
    assert source_cells(engine, worktree, context, output, 0, "v") == {("lhs", 0, "k"), ("lhs", 1, "k")}
    for row in [0, 1]:
        impact = trace(engine, worktree, "dev", data["lhs"].id, row)
        assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [0]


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


@pytest.mark.parametrize("duplicates", [False, True])
@pytest.mark.parametrize(
    ("predicate", "right", "contexts"),
    [
        ("a.k IN (SELECT b.k FROM rhs b)", "(7),(NULL),(8)", [[0], [1], [0, 1, 2]]),
        ("a.k IN (SELECT b.k FROM rhs b)", "(7),(8)", [[0], [0, 1], [0, 1]]),
        ("EXISTS (SELECT 1 FROM rhs b WHERE b.k=a.k)", "(7),(NULL),(8)", [[0], [0, 1, 2], [0, 1, 2]]),
    ],
)
def test_mark_proof_for_each_truth_value(services, duplicates, predicate, right, contexts):
    left = "(1,7),(2,9),(3,NULL)"
    if duplicates:
        left += ",(1,7)"
        right += ",(7)"
    inputs = {
        "lhs": f"SELECT * FROM (VALUES {left}) t(id,k)",
        "rhs": f"SELECT * FROM (VALUES {right}) t(k)",
    }
    query = f"SELECT id, {predicate} AS v FROM lhs a ORDER BY id"
    wt, engine, ctx, data = run_set(services, inputs, query)
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ").replace(
        "FROM rhs ", f"FROM {qi(data['rhs'].table)} "
    )
    records = ctx.db.execute(native).fetchall()
    assert ctx.db.execute(f"SELECT id,v FROM {qi(output.relation)} ORDER BY rowid").fetchall() == records
    for row, (identifier, mark) in enumerate(records):
        origin = Lineage(engine).explain(wt, "dev", output.id, row, "v", page_size=100)
        assert origin["complete"] and origin["value"] is mark
        expected = list(contexts[identifier - 1])
        if duplicates and 0 in expected:
            expected.append(data["rhs"].count - 1)
        assert [c["row"] for c in origin["context"] if c["node"] == "rhs"] == expected
        assert origin["contributions"] == []
    for row in range(data["rhs"].count):
        result = trace(engine, wt, "dev", data["rhs"].id, row)
        assert result["complete"]
        expected = [
            i
            for i, (identifier, _) in enumerate(records)
            if (0 if duplicates and row == data["rhs"].count - 1 else row) in contexts[identifier - 1]
        ]
        assert [r["row"] for r in result["steps"][0].get("rows", [])] == expected


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        ("a.k NOT IN (SELECT b.k FROM rhs b)", []),
        ("a.k NOT IN (SELECT b.k FROM rhs b WHERE FALSE)", [1, 2, 3]),
        ("a.k > ALL (SELECT b.k FROM rhs b WHERE FALSE)", [1, 2, 3]),
        ("a.k > ALL (SELECT b.k FROM rhs b)", []),
    ],
)
def test_empty_and_unknown_quantified_filters(services, clause, expected):
    inputs = {
        "lhs": "SELECT * FROM (VALUES (1,7),(2,9),(3,NULL)) t(id,k)",
        "rhs": "SELECT * FROM (VALUES (7),(7),(NULL)) t(k)",
    }
    query = f"SELECT a.id FROM lhs a WHERE {clause} ORDER BY id"
    wt, engine, ctx, data = run_set(services, inputs, query)
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ").replace(
        "FROM rhs ", f"FROM {qi(data['rhs'].table)} "
    )
    assert ctx.db.execute(native).fetchall() == [(i,) for i in expected]
    assert ctx.db.execute(f"SELECT id FROM {qi(data['result'].table)} ORDER BY id").fetchall() == [
        (i,) for i in expected
    ]
    impact = trace(engine, wt, "dev", data["lhs"].id, 1)
    assert impact["complete"]
    if not expected:
        reason = impact["steps"][0]["reason"]
        assert "NULL" in reason["evaluated"]
        assert ("rhs", 2, "k") in [(c["node"], c["row"], c["column"]) for c in reason["cells"]]


@pytest.mark.parametrize(
    ("left", "right", "comparison"),
    [
        ("'ABC'", "'abc'", "a.k COLLATE NOCASE = b.k"),
        ("1.000000000000000001::DECIMAL(38,18)", "1.000000000000000001::DECIMAL(38,18)", "a.k=b.k"),
        (
            "TIMESTAMP_NS '2020-01-01 00:00:00.000000001'",
            "TIMESTAMP_NS '2020-01-01 00:00:00.000000001'",
            "a.k=b.k",
        ),
        (
            "'12345678-0000-0000-0000-000000000001'::UUID",
            "'12345678-0000-0000-0000-000000000001'::UUID",
            "a.k=b.k",
        ),
    ],
)
def test_native_lookup_types(services, left, right, comparison):
    inputs = {
        "lhs": f"SELECT * FROM (VALUES ({left}),({left}),(NULL)) s(k)",
        "rhs": f"SELECT * FROM (VALUES ({right},1),(NULL,2),(NULL,2)) s(k,n)",
    }
    query = f"SELECT (SELECT b.n FROM rhs b WHERE {comparison}) AS v FROM lhs a ORDER BY v"
    wt, engine, ctx, data = run_set(services, inputs, query)
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ").replace(
        "FROM rhs ", f"FROM {qi(data['rhs'].table)} "
    )
    actual = ctx.db.execute(f"SELECT v FROM {qi(data['result'].relation)} ORDER BY rowid").fetchall()
    assert actual == ctx.db.execute(native).fetchall() == [(1,), (1,), (None,)]
    for row in range(3):
        assert source_cells(engine, wt, ctx, data["result"], row, "v") == (
            {("rhs", 0, "n")} if row < 2 else set()
        )
    impact = trace(engine, wt, "dev", data["rhs"].id, 0)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [0, 1]
    assert engine.column_lineage.describe(wt, "dev", "result", "result", "v")["complete"]


def test_grouped_membership_excludes_the_group_that_failed_having(services):
    inputs = {"lhs": "SELECT 'ABC' AS k", "rhs": "SELECT * FROM (VALUES ('ABC'),('abc'),('abc')) t(k)"}
    query = "SELECT a.k FROM lhs a WHERE a.k COLLATE NOCASE IN (SELECT b.k FROM rhs b GROUP BY b.k HAVING count(*)>1)"
    wt, engine, ctx, data = run_set(services, inputs, query)
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ").replace(
        "FROM rhs ", f"FROM {qi(data['rhs'].table)} "
    )
    assert (
        ctx.db.execute(native).fetchall()
        == ctx.db.execute(f"SELECT k FROM {qi(data['result'].table)}").fetchall()
        == [("ABC",)]
    )
    origin = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "k")
    assert origin["complete"] and [c["row"] for c in origin["context"] if c["node"] == "rhs"] == [1, 2]
    for row in range(3):
        impact = trace(engine, wt, "dev", data["rhs"].id, row)
        assert impact["complete"] and [r["row"] for r in impact["steps"][0].get("rows", [])] == (
            [0] if row else []
        )


def native_rows(context, data, query, columns):
    """The captured output, after checking it against the query run natively."""
    native = query
    for name, dataset in data.items():
        native = native.replace(f"FROM {name} ", f"FROM {qi(dataset.table)} ")
        native = native.replace("{{ " + name + " }}", qi(dataset.table))
    output = data["result"]
    rows = context.db.execute(f"SELECT {columns} FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    assert rows == context.db.execute(native).fetchall()
    return rows


def impacted(engine, worktree, dataset, row):
    impact = trace(engine, worktree, "dev", dataset.id, row, page_size=100)
    assert impact["complete"], impact
    (step,) = impact["steps"]
    return step["state"], sorted(r["row"] for r in step.get("rows", []))


@pytest.mark.parametrize("key_clause", ["", "USING KEY (id)"])
def test_data_dependent_recursion_traces_its_survivors(services, key_clause):
    inputs = {"lhs": "SELECT * FROM (VALUES (1,0),(1,0),(2,NULL)) t(id,v)"}
    query = (
        f"WITH RECURSIVE c(id,v) {key_clause} AS (SELECT id,v FROM lhs a UNION "
        "SELECT id,v+1 FROM c WHERE v<2) SELECT id,v FROM c ORDER BY id,v"
    )
    wt, engine, ctx, data = run_set(services, inputs, query)
    rows = native_rows(ctx, data, query, "id,v")
    output = data["result"]
    assert output.set_query
    origins = [source_cells(engine, wt, ctx, output, row, "v") for row in range(len(rows))]
    # Equal seed rows are one tuple and one key: both trace.
    tied = {("lhs", 0, "v"), ("lhs", 1, "v")}
    if key_clause:
        # Each key keeps its last forwarded row.
        assert rows == [(1, 2), (2, None)]
        assert origins == [tied, {("lhs", 2, "v")}]
        assert [impacted(engine, wt, data["lhs"], r)[1] for r in range(3)] == [[0], [0], [1]]
    else:
        assert rows == [(1, 0), (1, 1), (1, 2), (2, None)]
        assert origins == [tied, tied, tied, {("lhs", 2, "v")}]
        assert [impacted(engine, wt, data["lhs"], r)[1] for r in range(3)] == [[0, 1, 2], [0, 1, 2], [3]]
    definition = analyze(query, {"lhs": {"id": "INTEGER", "v": "INTEGER"}})[1]
    assert definition["refs"] == [("lhs", "v")]
    selection = next(
        c
        for c in definition["selection"]
        if c["expression"] == ("USING KEY" if key_clause else "UNION DISTINCT")
    )
    assert ("lhs", "id") in selection["refs"]


def test_recursive_union_traces_each_tuple_to_its_first_iteration(services):
    inputs = {
        "start": "SELECT * FROM (VALUES (1),(1)) t(n)",
        "edges": "SELECT * FROM (VALUES (1,2),(1,3),(2,4),(3,4),(4,1),(4,5),(2,NULL),(5,5)) t(src,dst)",
    }
    query = (
        "WITH RECURSIVE g(n) AS (SELECT n FROM start s UNION SELECT e.dst FROM g JOIN {{ edges }} e ON e.src = g.n) "
        "SELECT n FROM g ORDER BY n NULLS LAST"
    )
    wt, engine, ctx, data = run_set(services, inputs, query)
    assert native_rows(ctx, data, query, "n") == [(1,), (2,), (3,), (4,), (5,), (None,)]
    origin = {row: source_cells(engine, wt, ctx, data["result"], row, "n") for row in range(6)}
    # 4 is reached twice in the second iteration; 1 and 5 again later, which DuckDB discards.
    assert origin == {
        0: {("start", 0, "n"), ("start", 1, "n")},
        1: {("edges", 0, "dst")},
        2: {("edges", 1, "dst")},
        3: {("edges", 2, "dst"), ("edges", 3, "dst")},
        4: {("edges", 5, "dst")},
        5: {("edges", 6, "dst")},
    }
    assert impacted(engine, wt, data["start"], 0) == ("duplicated", [0, 1, 2, 3, 4, 5])
    expected = {0: [1, 3, 4, 5], 1: [2, 3, 4], 2: [3, 4], 3: [3, 4], 5: [4], 6: [5]}
    for row, rows in expected.items():
        assert impacted(engine, wt, data["edges"], row)[1] == rows, row
    for row in (4, 7):
        assert impacted(engine, wt, data["edges"], row) == ("discarded", []), row


def test_keyed_recursion_keeps_a_key_row_that_an_iteration_repeats(services):
    inputs = {"lhs": "SELECT * FROM (VALUES (1,0),(1,0),(2,5),(3,0)) t(id,v)"}
    query = (
        "WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT id,v FROM lhs a UNION "
        "SELECT id, CASE WHEN id=2 THEN v ELSE v+1 END FROM c WHERE v<2 OR id=2) SELECT id,v FROM c ORDER BY id"
    )
    wt, engine, ctx, data = run_set(services, inputs, query)
    assert native_rows(ctx, data, query, "id,v") == [(1, 2), (2, 5), (3, 2)]
    origin = {row: source_cells(engine, wt, ctx, data["result"], row, "v") for row in range(3)}
    assert origin == {0: {("lhs", 0, "v"), ("lhs", 1, "v")}, 1: {("lhs", 2, "v")}, 2: {("lhs", 3, "v")}}
    assert [impacted(engine, wt, data["lhs"], r)[1] for r in range(4)] == [[0], [0], [1], [2]]


@pytest.mark.parametrize("union", ["UNION", "UNION ALL"])
def test_keyed_recursion_traces_a_replaced_key_to_its_last_row(services, union):
    inputs = {
        "lhs": "SELECT * FROM (VALUES (1,'a'),(2,'b')) t(id,v)",
        "upd": "SELECT * FROM (VALUES (1,2,'z'),(9,9,'q')) t(src,id,v)",
    }
    query = (
        f"WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT id,v FROM lhs a {union} "
        "SELECT u.id, u.v FROM c JOIN {{ upd }} u ON u.src = c.id) SELECT id,v FROM c ORDER BY id"
    )
    wt, engine, ctx, data = run_set(services, inputs, query)
    assert native_rows(ctx, data, query, "id,v") == [(1, "a"), (2, "z")]
    origin = {row: source_cells(engine, wt, ctx, data["result"], row, "v") for row in range(2)}
    assert origin == {0: {("lhs", 0, "v")}, 1: {("upd", 0, "v")}}
    assert impacted(engine, wt, data["lhs"], 0)[1] == [0, 1]
    assert impacted(engine, wt, data["lhs"], 1) == ("discarded", [])
    assert impacted(engine, wt, data["upd"], 0)[1] == [1]
    assert impacted(engine, wt, data["upd"], 1) == ("discarded", [])


@pytest.mark.parametrize("value", [0, 5])
def test_keyed_recursion_compares_a_returning_key_with_its_current_row(services, value):
    # Key 2 comes back in the second iteration, after an iteration that did not forward it.
    inputs = {"lhs": "SELECT * FROM (VALUES (1,0),(2,0)) t(id,v)"}
    query = (
        "WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT id,v FROM lhs a UNION "
        f"SELECT CASE WHEN v=1 THEN 2 ELSE id END, CASE WHEN v=1 THEN v+{value - 1} ELSE v+1 END "
        "FROM c WHERE id=1 AND v<2) SELECT id,v FROM c ORDER BY id"
    )
    wt, engine, ctx, data = run_set(services, inputs, query)
    assert native_rows(ctx, data, query, "id,v") == [(1, 1), (2, value)]
    origin = {row: source_cells(engine, wt, ctx, data["result"], row, "v") for row in range(2)}
    impacts = [impacted(engine, wt, data["lhs"], r) for r in range(2)]
    if value == 0:
        # The returning row equals the key's row: DuckDB forwards nothing and keeps the seed row.
        assert origin == {0: {("lhs", 0, "v")}, 1: {("lhs", 1, "v")}}
        assert impacts == [("kept", [0]), ("kept", [1])]
    else:
        assert origin == {0: {("lhs", 0, "v")}, 1: {("lhs", 0, "v")}}
        assert impacts == [("duplicated", [0, 1]), ("discarded", [])]


@pytest.mark.parametrize(
    "query",
    [
        # Two different candidates for key 3 in one iteration.
        "WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT id,v FROM lhs a UNION "
        "SELECT 3, v+id FROM c WHERE id<3) SELECT id,v FROM c ORDER BY id",
        # Two different seed rows for key 1.
        "WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT 1, v FROM lhs a UNION ALL "
        "SELECT id, v FROM c WHERE FALSE) SELECT id,v FROM c ORDER BY id",
        # REPLACE maps keys 2 and 3 to key 1 with different rows.
        "WITH RECURSIVE c(id,v) USING KEY (id) AS (SELECT id,v FROM lhs a UNION "
        "SELECT * REPLACE (id // 2 AS id, v + 1 AS v) FROM c WHERE v < 7) SELECT id,v FROM c ORDER BY id",
    ],
)
def test_keyed_recursion_with_different_candidates_for_a_key_runs_natively(services, query):
    # DuckDB keeps the last one in the order of its working and key tables.
    inputs = {"lhs": "SELECT * FROM (VALUES (1,0),(2,5)) t(id,v)"}
    _, _, ctx, data = run_set(services, inputs, query)
    native_rows(ctx, data, query, "id,v")
    assert not data["result"].set_query


RECURSIVE_INPUTS = {
    "start": "SELECT * FROM (VALUES (1, [1]),(1, [1]),(7, NULL)) t(n, tag)",
    "edges": "SELECT * FROM (VALUES (1,2,0.0::DOUBLE),(1,3,-0.0::DOUBLE),(2,4,'nan'::DOUBLE),(3,4,'nan'::DOUBLE),"
    "(4,1,1.5),(4,5,2.0),(2,NULL,NULL),(5,5,3.0)) t(src,dst,w)",
}
WALK = "SELECT e.dst FROM g JOIN {{ edges }} e ON e.src = g.n"


@pytest.mark.parametrize(
    ("query", "columns", "captured"),
    [
        (
            "WITH RECURSIVE g(node) AS (SELECT n AS x FROM start s UNION SELECT e.dst AS y FROM g "
            "JOIN {{ edges }} e ON e.src = g.node) SELECT node FROM g ORDER BY node NULLS LAST",
            "node",
            True,
        ),
        (
            "WITH RECURSIVE g(n) AS (SELECT n FROM start s UNION SELECT b.dst FROM g JOIN {{ edges }} a "
            "ON a.src = g.n JOIN {{ edges }} b ON b.src = a.dst) SELECT n FROM g ORDER BY n NULLS LAST",
            "n",
            True,
        ),
        # -0.0 equals 0.0 and NaN equals NaN when UNION compares tuples.
        (
            "WITH RECURSIVE g(n, w) AS (SELECT n, 0.0::DOUBLE FROM start s UNION SELECT e.dst, e.w FROM g "
            "JOIN {{ edges }} e ON e.src = g.n) SELECT n, w FROM g ORDER BY n NULLS LAST, w",
            "n, w",
            True,
        ),
        (
            "WITH RECURSIVE g(n, tag) AS (SELECT n, tag FROM start s UNION SELECT e.dst, list_append(g.tag, 0)[1:1] "
            "FROM g JOIN {{ edges }} e ON e.src = g.n) SELECT n, tag FROM g ORDER BY n NULLS LAST, tag",
            "n, tag",
            True,
        ),
        (
            "WITH RECURSIVE r(a, b, v) USING KEY (a, b) AS (SELECT n, n % 2, 0 FROM start s UNION "
            "SELECT r.a, r.b, r.v + 1 FROM r WHERE r.v < 3) SELECT * FROM r ORDER BY a, b",
            "a, b, v",
            True,
        ),
        # NULL keys are one key.
        (
            "WITH RECURSIVE r(k, v) USING KEY (k) AS (SELECT e.dst, e.src FROM {{ edges }} e WHERE e.src = 2 "
            "UNION SELECT r.k, r.v + 1 FROM r WHERE r.v < 4) SELECT * FROM r ORDER BY k NULLS LAST",
            "k, v",
            True,
        ),
        (
            f"WITH RECURSIVE g(n) AS (SELECT n FROM start s UNION {WALK}) SELECT g.n, e.w FROM g "
            "LEFT JOIN {{ edges }} e ON e.src = g.n ORDER BY g.n NULLS LAST, e.w, e.dst",
            "n, w",
            True,
        ),
        (
            f"WITH RECURSIVE g(n) AS (SELECT n FROM start s UNION {WALK}) SELECT a.n, b.n AS m FROM g a "
            "JOIN g b ON b.n = a.n + 1 ORDER BY a.n",
            "n, m",
            True,
        ),
        # UNION ALL forwards both equal seed rows of key 1 to the last iteration,
        # whose result row could keep only one of them.
        (
            "WITH RECURSIVE r(k, v) USING KEY (k) AS (SELECT n, 0 FROM start s UNION ALL "
            "SELECT r.k, r.v + 1 FROM r WHERE r.v < 2) SELECT * FROM r ORDER BY k",
            "k, v",
            False,
        ),
        (
            "WITH RECURSIVE r(k, v) USING KEY (k) AS (SELECT DISTINCT n, 0 FROM start s UNION ALL "
            "SELECT r.k, r.v + 1 FROM r WHERE r.v < 2) SELECT * FROM r ORDER BY k",
            "k, v",
            True,
        ),
        # A collation can merge tuples that the stored iterations compare by bytes.
        (
            "WITH RECURSIVE g(n, s) AS (SELECT n, 'a' COLLATE nocase FROM start s UNION SELECT e.dst, 'A' "
            "FROM g JOIN {{ edges }} e ON e.src = g.n) SELECT n, s FROM g ORDER BY n NULLS LAST, s",
            "n, s",
            False,
        ),
        # Deeper recursions than 32 iterations run natively.
        (
            "WITH RECURSIVE g(n) AS (SELECT n FROM start s UNION SELECT n + 1 FROM g WHERE n < 40) "
            "SELECT n FROM g ORDER BY n",
            "n",
            False,
        ),
    ],
)
def test_data_dependent_recursion_edge_cases(services, query, columns, captured):
    wt, engine, ctx, data = run_set(services, RECURSIVE_INPUTS, query)
    output = data["result"]
    native_rows(ctx, data, query, columns)
    assert bool(output.set_query) == captured
    if not captured:
        return
    for row in range(output.count):
        for column in output.columns:
            source_cells(engine, wt, ctx, output, row, column["name"])
    for name in RECURSIVE_INPUTS:
        if f"FROM {name} " in query or "{{ " + name + " }}" in query:
            for row in range(data[name].count):
                impacted(engine, wt, data[name], row)


NESTED_INPUTS = {
    "lhs": "SELECT * FROM (VALUES (1,7,1),(2,7,5),(3,NULL,6),(4,9,3),(5,8,9)) t(id,k,v)",
    "rhs": "SELECT * FROM (VALUES (8),(7),(9),(9)) t(k)",
}


def test_projected_membership_blames_the_outer_where_for_a_discarded_row(services):
    query = "SELECT id, k IN (SELECT b.k FROM rhs b) AS m FROM lhs a WHERE a.v > 2 ORDER BY id"
    wt, engine, _, data = run_set(services, NESTED_INPUTS, query)
    reason = trace(engine, wt, "dev", data["lhs"].id, 0)["steps"][0]["reason"]
    assert (reason["condition"], reason["evaluated"], reason["result"]) == ("v > 2", "1 > 2", False)
    assert [(c["node"], c["row"], c["column"]) for c in reason["cells"]] == [("lhs", 0, "v")]
    # Explanations name the inputs, never their storage relations or generation IDs.
    origin = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "m")
    assert origin["calculation"]["formula"] == 'a.k IN (SELECT b.k AS "k" FROM rhs AS "b")'


def test_grouped_membership_rejection_reads_a_group_that_passed_having(services):
    query = "SELECT a.id FROM lhs a WHERE a.k IN (SELECT b.k FROM rhs b GROUP BY b.k HAVING count(*) > 1)"
    wt, engine, _, data = run_set(services, NESTED_INPUTS, query)
    reason = trace(engine, wt, "dev", data["lhs"].id, 0)["steps"][0]["reason"]
    assert "data_" not in reason["condition"] and reason["evaluated"].endswith("FALSE.")
    # Row 1 (k=7) is its own group, which HAVING removed; row 2 (k=9) belongs to the kept group.
    assert [(c["node"], c["row"]) for c in reason["cells"]] == [("lhs", 0), ("rhs", 2)]


def test_false_outer_only_exists_term_needs_no_inner_row(services):
    query = "SELECT id, EXISTS (SELECT 1 FROM rhs b WHERE b.k=a.k AND a.v > 3) AS m FROM lhs a ORDER BY id"
    wt, engine, _, data = run_set(services, NESTED_INPUTS, query)
    origin = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "m", page_size=100)
    assert origin["complete"] and origin["value"] is False
    assert {c["node"] for c in origin["context"]} == {"lhs"}
    # rhs row 1 (k=7) matches id 2 and is compared for id 3 (NULL key). Ids 1 and 4
    # fail `a.v > 3` on their own, and id 5 matches rhs row 0 only.
    impact = trace(engine, wt, "dev", data["rhs"].id, 1)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [1, 2]
