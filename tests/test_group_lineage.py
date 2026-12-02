"""Grouped outputs, occurrence membership and static inputs against native DuckDB."""

import json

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
    assert result["complete"]
    assert [(c["row"], c["column"]) for c in result["contributions"]] in ([(0, "amount")], [(1, "amount")])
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
        ("arg_max(amount,weight,2)", "cutoff"),
        ("reservoir_quantile(amount,0.5,1)", "selected input occurrences"),
    ],
)
def test_unrecorded_aggregate_occurrences(services, formula, warning):
    worktree, engine, _, data, out, _ = run_query(
        services,
        f"SELECT {formula} AS v FROM {{{{ sales }}}}",
        "SELECT * FROM (VALUES (7,1),(7,1),(7,1)) t(amount,weight)",
    )
    response = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert not response["complete"] and warning in response["warnings"][0]
    assert response["coverage_category"] == "ambiguous"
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


def test_nested_group_key_reads_active_expression_on_subtotal(services):
    worktree, engine, _, _, out, rows = run_query(
        services,
        "SELECT year(d) AS y,d,sum(v) AS total FROM {{ sales }} GROUP BY ROLLUP(year(d), d)",
        "SELECT * FROM (VALUES (DATE '2024-01-01',3),(DATE '2024-02-01',4)) t(d,v)",
    )
    row = rows.index((2024, None, 7))
    assert origin(engine, worktree, out, row, "y")[0] == {(0, "d"), (1, "d")}
    assert not origin(engine, worktree, out, row, "d")[0]


@pytest.mark.parametrize("window", ["", " OVER ()"])
def test_distinct_nan_group_keeps_both_occurrences(services, window):
    worktree, engine, _, _, out, _ = run_query(
        services,
        f"SELECT count(DISTINCT v){window} AS n FROM {{{{ sales }}}}",
        "SELECT * FROM (VALUES ('NaN'::DOUBLE),(NULL),(1.0),('NaN'::DOUBLE)) t(v)",
    )
    lineage = Lineage(engine)
    groups = lineage.explain(worktree, "dev", out.id, 0, "n")["groups"]
    group = next(g for g in groups if g["key"] == "NaN")
    assert group == {"value": "NaN", "rows": 2, "key": "NaN"}
    response = lineage.explain(worktree, "dev", out.id, 0, "n", group=group["key"])
    assert response["complete"] and {c["row"] for c in response["contributions"]} == {0, 3}
    json.dumps(response, allow_nan=False)


def test_mixed_aggregates_on_distinct_groups_without_captured_keys(services):
    worktree, engine, _, _, out, rows = run_query(
        services,
        "SELECT DISTINCT region,sum(amount)/count(*) AS r,sum(amount)-sum(weight) AS d FROM {{ sales }} GROUP BY region",
        SOURCE,
    )
    assert not out.groups
    for i, (region, _, _) in enumerate(rows):
        members = [j for j, row in enumerate(DATA) if row[0] == region]
        amounts = {(j, "amount") for j in members if DATA[j][2] is not None}
        assert origin(engine, worktree, out, i, "d")[0] == amounts | {
            (j, "weight") for j in members if DATA[j][3] is not None
        }
        assert origin(engine, worktree, out, i, "r")[0] == amounts | {(j, "region") for j in members}


def test_distinct_collapsed_groups_keep_each_ordinary_operands_eligible_cells(services):
    worktree, engine, _, _, out, rows = run_query(
        services,
        "SELECT DISTINCT sum(a) FILTER (WHERE keep) - sum(b) AS v FROM {{ sales }} GROUP BY k",
        "SELECT * FROM (VALUES (1,1,1,true),(1,3,NULL,false),(2,2,2,true)) t(k,a,b,keep)",
    )
    assert rows == [(0,)]
    assert origin(engine, worktree, out, 0, "v")[0] == {(i, c) for i in [0, 2] for c in ["a", "b"]}


@pytest.mark.parametrize("function", ["count", "list"])
def test_existing_multi_argument_distinct_shorthand(services, function):
    call = function + "(DISTINCT a,b)"
    if function == "list":
        call = f"list_sort({call})"
    query = "SELECT " + call + " AS v FROM {{ sales }}"
    worktree, engine, _, _, out, _ = run_query(
        services,
        query,
        "SELECT * FROM (VALUES (1,1),(1,1),(NULL,2)) t(a,b)",
        native_query=query.replace(
            "DISTINCT a,b", "DISTINCT CASE WHEN a IS NULL OR b IS NULL THEN NULL ELSE (a,b) END"
        ),
    )
    result = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert result["complete"], result
    if function == "count":
        assert result["value"] == 1 and result["groups"][0]["rows"] == 2
        result = Lineage(engine).explain(worktree, "dev", out.id, 0, "v", group=result["groups"][0]["key"])
        assert result["complete"] and {c["row"] for c in result["contributions"]} == {0, 1}


def test_rollup_positional_integer_literal(services):
    worktree, engine, _, data, out, rows = run_query(
        services, "SELECT 5 AS k, region, sum(weight) AS s FROM {{ sales }} GROUP BY ROLLUP(1,2)", SOURCE
    )
    grand = rows.index((None, None, 4))
    assert origin(engine, worktree, out, grand, "s")[0] == {(0, "weight"), (1, "weight"), (2, "weight")}
    impact = trace(engine, worktree, "dev", data.id, 0)
    assert impact["complete"] and {r["row"] for r in impact["steps"][0]["rows"]} == {
        i for i, (k, region, _) in enumerate(rows) if k is None or region is None
    }


@pytest.mark.parametrize(
    ("width", "dtype"), [(8, "UTINYINT"), (9, "USMALLINT"), (17, "UINTEGER"), (33, "UBIGINT")]
)
def test_private_grouping_mask_preserves_the_high_bit(services, width, dtype):
    keys = ", ".join(f"k{i}" for i in range(width))
    dimensions = ", ".join(f"i AS k{j}" for j in range(width))
    worktree, engine, _, data, out, rows = run_query(
        services,
        f"SELECT {keys},count(*) AS n FROM {{{{ sales }}}} GROUP BY GROUPING SETS (({keys}), ())",
        f"SELECT {dimensions} FROM range(2) t(i)",
    )
    mask = list(out.groups.values())[-1]
    context = engine.context(worktree, "dev")
    assert context.db.execute(
        f'SELECT typeof("{mask}"),max("{mask}") FROM "{out.relation}" GROUP BY 1'
    ).fetchone() == (dtype, (1 << width) - 1)
    grand = next(i for i, row in enumerate(rows) if row[-1] == 2)
    assert origin(engine, worktree, out, grand, "k0")[0] == set()
    result = trace(engine, worktree, "dev", data.id, 0)
    assert result["complete"] and {r["row"] for r in result["steps"][0]["rows"]} == {
        grand,
        rows.index((0,) * width + (1,)),
    }


@pytest.mark.parametrize("formula", ["any_value(v ORDER BY pos)", "arg_max(v, 1, 1)"])
def test_choice_captures_value_and_row_together(services, formula):
    source = "SELECT * FROM (VALUES (1,0,NULL),(1,1,7),(1,1,7),(2,2,NULL)) t(k,pos,v)"
    query = f"SELECT k, {formula} AS chosen FROM {{{{ sales }}}} GROUP BY k ORDER BY k"
    wt, engine, ctx, data, out, rows = run_query(services, query, source)
    assert rows == [(1, [7] if formula.startswith("arg_max") else 7), (2, None)]
    (witness,) = out.witnesses.values()
    col = witness["column"]
    assert ctx.db.execute(f'SELECT typeof("{col}") FROM "{out.relation}" LIMIT 1').fetchone() == ("INTEGER",)
    winner, empty = ctx.db.execute(f'SELECT "{col}" FROM "{out.relation}" ORDER BY k').fetchall()
    assert winner[0] in {1, 2} and empty == (None,)
    assert origin(engine, wt, out, 0, "chosen")[0] == {(winner[0], "v")}
    assert origin(engine, wt, out, 1, "chosen")[0] == set()
    for i in range(4):
        impact = trace(engine, wt, "dev", data.id, i)
        assert impact["complete"] and impact["steps"][0]["row"] == int(i == 3)


def test_reservoir_that_fits_retains_every_non_null_occurrence(services):
    wt, engine, _, _, out, _ = run_query(
        services, "SELECT reservoir_quantile(amount,0.5,3) AS v FROM {{ sales }}", SOURCE
    )
    assert origin(engine, wt, out, 0, "v")[0] == {(0, "amount"), (1, "amount"), (3, "amount")}


def test_top_n_uses_stored_values_to_disambiguate_cutoff(services):
    wt, engine, _, _, out, rows = run_query(
        services,
        "SELECT arg_max(v,k,2) AS chosen FROM {{ sales }}",
        "SELECT * FROM (VALUES (7,2),(4,1),(3,1)) t(v,k)",
    )
    values = [7, 4, 3]
    assert origin(engine, wt, out, 0, "chosen")[0] == {(values.index(v), "v") for v in rows[0][0]}
