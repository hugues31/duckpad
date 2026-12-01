"""Grouped outputs, occurrence membership and static inputs against native DuckDB."""

import pytest
from test_reshape_lineage import column_refs, run_query
from test_window_lineage import origin

from duckpad.lineage import Lineage
from duckpad.row_impact import trace

DATA = [(None, "x", 2, 1), (None, "x", 2, 1), ("A", None, None, 2), ("A", "x", 3, None)]
SOURCE = """SELECT * FROM (VALUES
    (NULL,'x',2,1),(NULL,'x',2,1),('A',NULL,NULL,2),('A','x',3,NULL)
) t(region,category,amount,weight)"""


@pytest.mark.parametrize(
    "group",
    [
        "GROUPING SETS ((region,category), (region), (), (region))",
        "ROLLUP(region,category)",
        "ROLLUP(1,2)",
        "CUBE(region,category)",
    ],
)
def test_grouping_matrix(services, group):
    query = f"""SELECT region,category,grouping_id(region,category) AS mask,
       sum(amount) AS total, min(amount) AS lowest FROM {{{{ sales }}}} GROUP BY {group}"""
    worktree, engine, _, data, out, rows = run_query(services, query, SOURCE)
    assert column_refs(engine, worktree, "total") == ({"amount"}, {"region", "category"})
    expected = [[] for _ in DATA]
    for i, (region, category, mask, _, low) in enumerate(rows):
        members = [
            j
            for j, (r, c, _, _) in enumerate(DATA)
            if (mask & 2 or r == region) and (mask & 1 or c == category)
        ]
        for j in members:
            expected[j].append(i)
        assert origin(engine, worktree, out, i, "region")[0] == (
            set() if mask & 2 else {(j, "region") for j in members}
        )
        assert origin(engine, worktree, out, i, "mask")[0] == set()
        cells, result = origin(engine, worktree, out, i, "total")
        assert cells == {(j, "amount") for j in members if DATA[j][2] is not None}
        assert ("GROUPING(region) = 1" in result["calculation"]["selection"]) == bool(mask & 2)
        assert origin(engine, worktree, out, i, "lowest")[0] == {
            (j, "amount") for j in members if low is not None and DATA[j][2] == low
        }
    assert column_refs(engine, worktree, "mask") == (set(), {"region", "category"})
    for j in range(len(DATA)):
        impact = trace(engine, worktree, "dev", data.id, j, page_size=50)
        assert impact["complete"], impact
        assert [r["row"] for r in impact["steps"][0]["rows"]] == expected[j]
    out.groups.clear()
    response = Lineage(engine).explain(worktree, "dev", out.id, 0, "total")
    assert not response["complete"] and "GROUPING_ID" in response["warnings"][0]
    assert not trace(engine, worktree, "dev", data.id, 0)["complete"]


@pytest.mark.parametrize(
    ("formula", "columns", "members"),
    [
        ("product(amount)", ["amount"], [0, 1, 3]),
        ("countif(amount > 2)", ["amount"], [3]),
        ("bit_and(amount)", ["amount"], [0, 1, 3]),
        ("bool_or(amount > 1)", ["amount"], [0, 1, 3]),
        ("list(amount ORDER BY weight,amount)", ["amount"], [0, 1, 2, 3]),
        ("string_agg(category, ',' ORDER BY amount)", ["category"], [0, 1, 3]),
        ("histogram(amount)", ["amount"], [0, 1, 3]),
        ("max(amount,3)", ["amount"], [0, 1, 3]),
        ("arg_max_nulls_last(region,amount,1)", ["region"], [3]),
        ("mode() WITHIN GROUP (ORDER BY amount)", ["amount"], [0, 1]),
        ("percentile_disc(0.25) WITHIN GROUP (ORDER BY amount DESC)", ["amount"], [0, 1, 3]),
        ("median(amount)", ["amount"], [0, 1, 3]),
        ("quantile_cont(amount,0.5)", ["amount"], [0, 1, 3]),
        ("var_pop(amount)", ["amount"], [0, 1, 3]),
        ("weighted_avg(amount,weight)", ["amount", "weight"], [0, 1]),
        ("regr_count(DISTINCT amount,weight)", ["amount", "weight"], [0, 1]),
        ("covar_pop(DISTINCT amount,weight)", ["amount", "weight"], [0, 1]),
        ("approx_count_distinct(amount)", ["amount"], [0, 1, 3]),
        ("approx_quantile(amount,0.5)", ["amount"], [0, 1, 3]),
        ("first(amount ORDER BY weight DESC NULLS LAST)", ["amount"], [2]),
        ("last(amount ORDER BY weight NULLS LAST)", ["amount"], [3]),
        ("arg_max_null(amount,weight)", ["amount"], [2]),
        ("arg_max(region,amount)", ["region"], [3]),
    ],
)
def test_aggregate_families(services, formula, columns, members):
    worktree, engine, _, data, out, _ = run_query(
        services, f"SELECT {formula} AS v FROM {{{{ sales }}}}", SOURCE
    )
    refs, conditions = column_refs(engine, worktree, "v")
    assert set(columns) == refs
    if "ORDER BY weight" in formula:
        assert "weight" in conditions
    assert origin(engine, worktree, out, 0, "v")[0] == {(j, c) for j in members for c in columns}
    for j in range(len(DATA)):
        impact = trace(engine, worktree, "dev", data.id, j)
        assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [0]


def test_distinct_tuple_drilldown(services):
    worktree, engine, _, data, out, _ = run_query(
        services, "SELECT count(DISTINCT (amount,weight)) AS n FROM {{ sales }}", SOURCE
    )
    lineage = Lineage(engine)
    result = lineage.explain(worktree, "dev", out.id, 0, "n")
    assert result["complete"] and result["total"] == result["value"] == 3
    assert column_refs(engine, worktree, "n") == ({"amount", "weight"}, set())
    for item in result["groups"]:
        amount, weight = item["value"]
        members = [i for i, row in enumerate(DATA) if row[2:] == (amount, weight)]
        cells = lineage.explain(worktree, "dev", out.id, 0, "n", group=item["key"])
        assert cells["complete"] and item["rows"] == len(members)
        assert {(c["row"], c["column"]) for c in cells["contributions"]} == {
            (i, col) for i in members for col in ("amount", "weight")
        }
    assert trace(engine, worktree, "dev", data.id, 0)["complete"]


def test_tied_aggregate_selection(services):
    worktree, engine, _, data, out, _ = run_query(
        services, "SELECT first(amount ORDER BY weight) AS v FROM {{ sales }}", SOURCE
    )
    result = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert not result["complete"] and "Several input occurrences" in result["warnings"][0]
    assert column_refs(engine, worktree, "v") == ({"amount"}, {"weight"})
    assert trace(engine, worktree, "dev", data.id, 0)["complete"]


def test_hidden_keys_and_filtered_subtotals(services):
    query = """SELECT sum(amount) FILTER (WHERE weight = 1) AS total FROM {{ sales }}
        GROUP BY GROUPING SETS ((region), ()) HAVING count(*) > 1
        ORDER BY grouping(region), region NULLS FIRST"""
    worktree, engine, _, data, out, rows = run_query(services, query, SOURCE)
    assert rows == [(4,), (None,), (4,)]
    for i, members in enumerate(([0, 1], [], [0, 1])):
        assert origin(engine, worktree, out, i, "total")[0] == {(j, "amount") for j in members}
    assert [r["row"] for r in trace(engine, worktree, "dev", data.id, 0)["steps"][0]["rows"]] == [0, 2]


@pytest.mark.parametrize(
    ("formula", "warning"),
    [
        ("arg_max(amount,weight,1)", "cutoff"),
        ("reservoir_quantile(amount,0.5)", "selected input occurrences"),
    ],
)
def test_unrecorded_aggregate_occurrences(services, formula, warning):
    worktree, engine, _, data, out, _ = run_query(
        services, f"SELECT {formula} AS v FROM {{{{ sales }}}}", SOURCE
    )
    response = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert not response["complete"] and warning in response["warnings"][0]
    assert column_refs(engine, worktree, "v")[0] == {"amount"}
    assert trace(engine, worktree, "dev", data.id, 0)["complete"]


def test_binary_distinct_counts_pairs_and_keeps_each_occurrence(services):
    worktree, engine, _, _, out, rows = run_query(
        services,
        "SELECT regr_count(DISTINCT a,b) AS n FROM {{ sales }}",
        "SELECT * FROM (VALUES (1,1),(1,1),(1,2),(2,1),(2,NULL)) t(a,b)",
    )
    assert rows == [(3,)]
    assert origin(engine, worktree, out, 0, "n")[0] == {(i, col) for i in range(4) for col in ("a", "b")}


def test_tuple_drilldown_preserves_decimal_precision(services):
    worktree, engine, _, _, out, _ = run_query(
        services,
        "SELECT count(DISTINCT (amount, k)) AS n FROM {{ sales }}",
        "SELECT * FROM (VALUES (1.000000000000000001,1),(1.000000000000000002,1)) t(amount,k)",
    )
    lineage = Lineage(engine)
    groups = lineage.explain(worktree, "dev", out.id, 0, "n")["groups"]
    assert len(groups) == 2
    for i, group in enumerate(groups):
        response = lineage.explain(worktree, "dev", out.id, 0, "n", group=group["key"])
        assert response["complete"] and {c["row"] for c in response["contributions"]} == {i}
