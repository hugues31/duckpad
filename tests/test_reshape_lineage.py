"""End-to-end comparisons with native DuckDB for SQL reshapes."""

from collections import Counter

import pytest
from helpers import join_run

from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import qi

SALES = """SELECT * FROM (VALUES
    (1,'x',2,1),(1,'x',2,2),(1,'y',NULL,3),(NULL,'x',5,4)
) t(region,channel,amount,seq)"""

PIVOTS = [
    "PIVOT {{ sales }} ON upper(channel) USING sum(amount*2) AS total, first(amount ORDER BY seq DESC) AS sample GROUP BY region",
    "SELECT * FROM {{ sales }} PIVOT(sum(amount*2) AS total, first(amount ORDER BY seq DESC) AS sample FOR upper(channel) IN ('X','Y'))",
    "WITH filtered AS (SELECT * FROM {{ sales }} WHERE seq > 0) PIVOT filtered ON upper(channel) USING sum(amount*2) AS total, first(amount ORDER BY seq DESC) AS sample GROUP BY region",
    "WITH amounts AS (PIVOT {{ sales }} ON upper(channel) USING sum(amount*2) AS total, first(amount ORDER BY seq DESC) AS sample GROUP BY region) SELECT * FROM amounts ORDER BY region",
    "SELECT * FROM (SELECT * FROM {{ sales }} PIVOT(sum(amount*2) AS total, first(amount ORDER BY seq DESC) AS sample FOR upper(channel) IN ('X','Y'))) amounts ORDER BY region",
]

UNPIVOTS = [
    "UNPIVOT {{ sales }} ON COLUMNS(* EXCLUDE (region,channel)) INTO NAME field VALUE measure",
    "UNPIVOT {{ sales }} ON COLUMNS('^(amount|seq)$') INTO NAME field VALUE measure",
    "UNPIVOT {{ sales }} ON COLUMNS(lambda n: n = 'seq' OR n = 'amount') INTO NAME field VALUE measure",
    "SELECT * FROM {{ sales }} UNPIVOT INCLUDE NULLS (measure FOR field IN (amount * 2 AS doubled, seq))",
    "WITH entries AS (UNPIVOT {{ sales }} ON COLUMNS(* EXCLUDE (region,channel)) INTO NAME field VALUE measure) SELECT * FROM entries ORDER BY measure",
    "SELECT * FROM (SELECT * FROM {{ sales }} UNPIVOT INCLUDE NULLS (measure FOR field IN (amount * 2 AS doubled,seq))) entries ORDER BY measure",
]


def reshape_project(projects, query, source=SALES):
    return projects.create(
        "SQL reshape",
        {
            "flow": {
                "nodes": [{"id": n} for n in ("sales", "result")],
                "edges": [
                    {
                        "id": "sales",
                        "source": "sales",
                        "source_handle": "result",
                        "target": "result",
                        "target_handle": "sales",
                    }
                ],
            },
            "node_sql": {
                "nodes/sales.sql": "-- @output result\n" + source,
                "nodes/result.sql": "-- @input sales\n-- @output result\n" + query,
            },
        },
    )["id"]


def run_query(services, query, source=SALES, *, native_query=None):
    store, projects, _, engine = services
    worktree = reshape_project(projects, query, source)
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success", run["nodes"]
    context = engine.context(worktree, "dev")
    data, output = (context.outputs[n]["result"] for n in ("sales", "result"))
    native = (native_query or query).replace("{{ sales }}", qi(data.table))
    assert [(c["name"], c["type"]) for c in output.columns] == [
        r[:2] for r in context.db.execute("DESCRIBE " + native).fetchall()
    ]
    columns = ",".join(qi(output.stored(c["name"])) for c in output.columns)
    records = context.db.execute(f"SELECT {columns} FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    assert Counter(map(repr, records)) == Counter(map(repr, context.db.execute(native).fetchall()))
    return worktree, engine, context, data, output, records


def source_cells(engine, worktree, context, dataset, row, column):
    if dataset.node == "sales":
        return {(row, column)}
    result = Lineage(engine).explain(worktree, "dev", dataset.id, row, column, page_size=100)
    assert result["complete"] and result["total"] == len(result["contributions"]), result
    return {
        ref
        for cell in result["contributions"]
        for ref in source_cells(
            engine, worktree, context, context.datasets[cell["dataset"]], cell["row"], cell["column"]
        )
    }


def column_refs(engine, worktree, column):
    result = engine.column_lineage.describe(worktree, "dev", "result", "result", column)
    assert result["complete"], result
    step = next(s for s in result["steps"] if s["id"] == result["root"])
    return {c["column"] for c in step["inputs"]}, {
        c["column"] for s in step["selection"] for c in s["inputs"]
    }


@pytest.mark.parametrize("query", PIVOTS)
def test_pivot_matrix(services, query):
    worktree, engine, context, data, output, rows = run_query(services, query)
    for name in ("X_total", "X_sample", "Y_total", "Y_sample"):
        refs, selection = column_refs(engine, worktree, name)
        assert refs == {"amount"} and {"channel", "region"} <= selection
    for row, (region, *_) in enumerate(rows):
        for col, ids in {
            "X_total": [0, 1] if region else [3],
            "X_sample": [1] if region else [3],
            "Y_total": [],
            "Y_sample": [2] if region else [],
        }.items():
            assert source_cells(engine, worktree, context, output, row, col) == {(i, "amount") for i in ids}
        members = [0, 1, 2] if region else [3]
        assert source_cells(engine, worktree, context, output, row, "region") == {
            (i, "region") for i in members
        }
        for i in members:
            impact = trace(engine, worktree, "dev", data.id, i)
            assert impact["complete"], impact
            assert [r["row"] for r in impact["steps"][0]["rows"]] == [row]


@pytest.mark.parametrize("query", UNPIVOTS)
def test_unpivot_matrix(services, query):
    worktree, engine, context, data, output, rows = run_query(services, query)
    assert column_refs(engine, worktree, "measure")[0] == {"amount", "seq"}
    assert column_refs(engine, worktree, "field")[0] == set()
    seen = set()
    inputs = context.db.execute(
        f"SELECT region,channel,amount,seq FROM {qi(data.relation)} ORDER BY rowid"
    ).fetchall()
    for i, (region, channel, amount, seq) in enumerate(inputs):
        impact = trace(engine, worktree, "dev", data.id, i)
        assert impact["complete"], impact
        for r in impact["steps"][0]["rows"]:
            row = r["row"]
            assert row not in seen
            seen.add(row)
            field = rows[row][2]
            expected = seq if field == "seq" else amount
            if field == "doubled" and expected is not None:
                expected *= 2
            assert rows[row] == (region, channel, field, expected)
            assert source_cells(engine, worktree, context, output, row, "measure") == {
                (i, "amount" if field == "doubled" else field)
            }
            assert source_cells(engine, worktree, context, output, row, "region") == {(i, "region")}
            assert not source_cells(engine, worktree, context, output, row, "field")
    assert seen == set(range(len(rows)))


@pytest.mark.parametrize(
    ("query", "expected", "origins", "refs", "impact"),
    [
        (
            "PIVOT {{ sales }} ON upper(channel) USING sum(amount*2) AS total GROUP BY region "
            "ORDER BY region NULLS FIRST LIMIT 1 OFFSET 1",
            [(1, 8, None)],
            {(0, "X_total"): {(0, "amount"), (1, "amount")}, (0, "Y_total"): set()},
            {"amount"},
            {0: [0], 2: [0], 3: []},
        ),
        (
            "UNPIVOT {{ sales }} ON amount, seq INTO NAME field VALUE measure ORDER BY measure DESC, field LIMIT 3",
            [(None, "x", "amount", 5), (None, "x", "seq", 4), (1, "y", "seq", 3)],
            {(0, "measure"): {(3, "amount")}, (2, "measure"): {(2, "seq")}},
            {"amount", "seq"},
            {0: [], 2: [2], 3: [0, 1]},
        ),
    ],
)
def test_reshape_statements_sort_and_page_their_result(services, query, expected, origins, refs, impact):
    """DuckDB sorts and pages PIVOT and UNPIVOT statements with trailing ORDER BY, LIMIT and OFFSET."""
    worktree, engine, context, data, output, rows = run_query(services, query)
    native = query.replace("{{ sales }}", qi(data.table))
    assert rows == context.db.execute(native).fetchall() == expected
    for (row, column), cells in origins.items():
        assert source_cells(engine, worktree, context, output, row, column) == cells
        assert column_refs(engine, worktree, column)[0] == refs
    for i, reached in impact.items():
        result = trace(engine, worktree, "dev", data.id, i)
        assert result["complete"], result
        assert [r["row"] for r in result["steps"][0].get("rows", [])] == reached


def test_ambiguous_unpivot_label_reports_coverage(services):
    worktree, engine, _, _, output, _ = run_query(
        services,
        "UNPIVOT {{ sales }} ON amount AS n, seq AS n INTO NAME field VALUE measure",
        "SELECT 2 AS amount, 2 AS seq",
    )
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "measure")
    assert not result["complete"] and "same label" in result["warnings"][0]


def test_dynamic_labels_survive_identifier_collisions_and_missing_winners(services):
    worktree, engine, context, _, output, rows = run_query(
        services,
        "PIVOT {{ sales }} ON category USING first(amount) GROUP BY region",
        "SELECT * FROM (VALUES (1,'Web',NULL::INT),(1,'web',8),(1,'Web',NULL::INT)) t(region,category,amount)",
    )
    assert rows == [(1, None, 8)]
    left = source_cells(engine, worktree, context, output, 0, "Web")
    assert left in ({(0, "amount")}, {(2, "amount")})
    assert source_cells(engine, worktree, context, output, 0, "web_1") == {(1, "amount")}
    assert column_refs(engine, worktree, "web_1")[0] == {"amount"}
    output.witnesses.clear()
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "Web")
    assert not result["complete"] and "winning input row" in result["warnings"][0]


def test_static_reshape_columns_before_execution(services):
    _, projects, _, engine = services
    fixed = reshape_project(projects, PIVOTS[1])
    refs, conditions = column_refs(engine, fixed, "X_sample")
    assert refs == {"amount"} and conditions >= {"channel", "region", "seq"}
    dynamic = reshape_project(projects, PIVOTS[0])
    result = engine.column_lineage.describe(dynamic, "dev", "result", "result", "X_total")
    assert not result["complete"]
    assert result["outputs"][0]["run_nodes"] == ["result"]
    assert not engine.pool.find(dynamic, "dev") or not engine.pool.find(dynamic, "dev").outputs


def test_unpivot_null_rejection_and_default_output_names(services):
    worktree, engine, context, data, output, rows = run_query(
        services,
        "UNPIVOT {{ sales }} ON amount,seq",
        "SELECT * FROM (VALUES (1,NULL::INT,NULL::INT),(2,3,4)) t(region,amount,seq)",
    )
    assert rows == [(2, "amount", 3), (2, "seq", 4)]
    assert source_cells(engine, worktree, context, output, 1, "value") == {(1, "seq")}
    impact = trace(engine, worktree, "dev", data.id, 0)
    assert impact["complete"] and impact["steps"][0]["state"] == "discarded"


def test_regex_uses_native_column_spelling(services):
    worktree, engine, context, _, output, rows = run_query(
        services,
        """UNPIVOT {{ sales }} ON COLUMNS('^M') INTO NAME field VALUE measure""",
        'SELECT 1 AS "MeasureA", 2 AS measureB',
    )
    assert rows == [(2, "MeasureA", 1)]
    assert column_refs(engine, worktree, "measure")[0] == {"MeasureA"}
    assert source_cells(engine, worktree, context, output, 0, "measure") == {(0, "MeasureA")}


def test_operator_category_in_list_is_not_mapped_to_its_labels(services):
    source = "SELECT * FROM (VALUES (1,1,10),(1,2,20),(2,10,30)) t(g,k,v)"
    # DuckDB reads the IN list as part of a boolean category named false/true.
    worktree, engine, _, _, output, rows = run_query(
        services, "PIVOT {{ sales }} ON k - 5 IN (-4, 5) USING sum(v) GROUP BY g", source
    )
    assert [c["name"] for c in output.columns] == ["g", "false", "true"]
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "false")
    assert not result["complete"] and "parentheses" in result["warnings"][0]
    worktree, engine, context, _, output, rows = run_query(
        services, "PIVOT {{ sales }} ON (k - 5) IN (-4, 5) USING sum(v) GROUP BY g", source
    )
    row = next(i for i, r in enumerate(rows) if r[0] == 1)
    assert source_cells(engine, worktree, context, output, row, "-4") == {(0, "v")}


def test_dynamic_operator_category_is_frozen_as_one_term(services):
    worktree, engine, context, _, output, _ = run_query(
        services,
        "PIVOT {{ sales }} ON k % 2 USING sum(v) GROUP BY g",
        "SELECT * FROM (VALUES (1,1,10),(1,2,20),(1,3,5)) t(g,k,v)",
    )
    assert [c["name"] for c in output.columns] == ["g", "0", "1"]
    assert output.pivot_labels == ["0", "1"]
    assert source_cells(engine, worktree, context, output, 0, "1") == {(0, "v"), (2, "v")}


def test_multiple_pivot_axes_preserve_category_tuples(services):
    source = "SELECT * FROM (VALUES (1,'a_b','c',1),(1,'a','b_c',2),(1,'a','b_c',2),(1,'a','b_c',8),(NULL,'a','b_c',NULL)) t(g,a,b,v)"
    query = "PIVOT {{ sales }} ON a,b USING median(v) GROUP BY g"
    worktree, engine, context, _, out, rows = run_query(services, query, source)
    assert out.pivot_labels == []
    row = next(i for i, r in enumerate(rows) if r[0] == 1)
    names = [c["name"] for c in out.columns]
    for col, value in zip(names[1:], rows[row][1:], strict=True):
        expected = {1: {0}, 2: {1, 2}, None: set()}[value]
        assert source_cells(engine, worktree, context, out, row, col) == {(i, "v") for i in expected}
        assert column_refs(engine, worktree, col) == ({"v"}, {"g", "a", "b"})


def test_ordered_multi_axis_pivot_with_numeric_labels(services):
    source = "SELECT i::INT AS id, (i%3)::INT AS g, (i%2)::INT AS k, i::INT AS v FROM range(513) t(i)"
    query = "PIVOT {{ sales }} ON g,k USING median(v) GROUP BY id ORDER BY id"
    worktree, engine, context, _, output, rows = run_query(services, query, source)
    assert rows[1][0] == 1
    assert source_cells(engine, worktree, context, output, 1, "1_1") == {(1, "v")}


def test_multiple_unpivot_values_and_repeated_labels(services):
    source = "SELECT * FROM (VALUES (1,2,3,4),(1,2,3,4),(1,NULL,3,4)) t(a,b,c,d)"
    query = "UNPIVOT {{ sales }} ON (a,b) AS pair,(c,d) AS pair INTO NAME k VALUE x,y"
    worktree, engine, context, _, out, rows = run_query(services, query, source)
    assert column_refs(engine, worktree, "y")[0] == {"b", "d"}
    source_data = context.outputs["sales"]["result"]
    reached = set()
    for input_row in range(source_data.count):
        impact = trace(engine, worktree, "dev", source_data.id, input_row)
        assert impact["complete"]
        reached.update(r["row"] for r in impact["steps"][0]["rows"])
    assert reached == set(range(len(rows)))
    for i, (_, x, _) in enumerate(rows):
        column = "b" if x == 1 else "d"
        cells = source_cells(engine, worktree, context, out, i, "y")
        assert len(cells) == 1 and next(iter(cells))[1] == column


def test_pivot_measures_report_the_aggregate_written(services):
    source = (
        "SELECT * FROM (VALUES (1,'x',2,true,'a'),(1,'x',3,false,'b')) t(region,channel,amount,flag,label)"
    )
    measures = {
        "product(amount)": "product",
        "entropy(amount)": "entropy",
        "bool_and(flag)": "bool_and",
        "string_agg(label)": "string_agg",
        "group_concat(label)": "string_agg",
        "list(label)": "list",
        "array_agg(label)": "list",
        "first(amount ORDER BY label)": "first",
        "sum(amount)": "sum",
        "sum(amount * 2)": "expression",
    }
    using = ", ".join(f"{measure} AS m{i}" for i, measure in enumerate(measures))
    worktree, engine, _, _, output, _ = run_query(
        services, f"PIVOT {{{{ sales }}}} ON channel IN ('x') USING {using} GROUP BY region", source
    )
    for i, operation in enumerate(measures.values()):
        result = Lineage(engine).explain(worktree, "dev", output.id, 0, f"x_m{i}")
        assert result["complete"] and result["kind"] == "pivot", result
        assert result["calculation"]["operation"] == operation, result["calculation"]
