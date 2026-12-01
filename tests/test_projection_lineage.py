"""DuckDB result and occurrence oracles for table functions and expanding projections."""

import pytest
from test_set_lineage import run_set

from duckpad.column_analysis import Incomplete, analyze
from duckpad.lineage import Lineage
from duckpad.projection import expanding, generated_query
from duckpad.row_impact import trace
from duckpad.sql_groups import parse_query
from duckpad.util import qi

INPUTS = {
    "items": """SELECT * FROM (VALUES
        (1, [7,7,NULL], {'x': 3, 'y': 5}),
        (2, [7], {'x': 3, 'y': 5}),
        (3, []::INT[], NULL),
        (4, NULL, {'x': NULL, 'y': 8})
    ) t(id, vals, s)"""
}
SCHEMA = {"items": {"id": "INTEGER", "vals": "INTEGER[]", "s": "STRUCT(x INTEGER, y INTEGER)"}}


@pytest.mark.parametrize(
    ("fields", "join", "origins"),
    [
        ("COLUMNS('^(id|vals)$')", "", ["id", "vals"]),
        ("COLUMNS(lambda c: c LIKE 'v%'), id", "", ["vals", "id"]),
        ("id, s.*", "", ["id", "s", "s"]),
        ("COLUMNS(* EXCLUDE (vals,s)) + 0, vals", "", ["id", "vals"]),
        ("*", " CROSS JOIN range(2) r(v)", ["id", "vals", "s", None]),
        ("id, UNNEST(s)", "", ["id", "s", "s"]),
        ("id, s.x AS x, struct_extract(s,'y') AS y", "", ["id", "s", "s"]),
        ("id, UNNEST(vals) AS v", "", ["id", "vals"]),
        ("id, u.v", " CROSS JOIN UNNEST(vals) u(v)", ["id", "vals"]),
        ("id, r.v", " CROSS JOIN range(2) r(v)", ["id", None]),
        ("id, r.v", " CROSS JOIN range(id) r(v)", ["id", "id"]),
    ],
)
def test_projection_matrix(services, fields, join, origins):
    order = "id, v" if " AS v" in fields or join else "id"
    query = f"SELECT {fields} FROM items{join} ORDER BY {order}"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    cols = [c["name"] for c in output.columns]
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in ctx.db.execute("DESCRIBE " + native).fetchall()
    ]
    rows = ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    assert rows == ctx.db.execute(native).fetchall()
    static = analyze(query, SCHEMA, output_names=cols)
    lineage = Lineage(engine)
    for i, origin in enumerate(origins):
        assert static[i]["refs"] == ([("items", origin)] if origin else [])
        column = engine.column_lineage.describe(wt, "dev", "result", "result", cols[i])
        assert column["complete"], column
        root = next(step for step in column["steps"] if step["id"] == column["root"])
        assert [(ref["node"], ref["column"]) for ref in root["inputs"]] == static[i]["refs"]
        for row, values in enumerate(rows):
            source_row = values[cols.index("id")] - 1
            r = lineage.explain(wt, "dev", output.id, row, cols[i])
            assert r["complete"], r["warnings"]
            assert [(c["row"], c["column"]) for c in r["contributions"]] == (
                [(source_row, origin)] if origin else []
            )
            if origin is None:
                assert "RANGE" in r["calculation"]["formula"]
            if "UNNEST(vals)" in query:
                assert any(c["column"] == "vals" and c["row"] == source_row for c in r["context"])
    for row in range(4):
        impact = trace(engine, wt, "dev", data["items"].id, row)
        assert impact["complete"], impact
        expected = [n for n, values in enumerate(rows) if values[cols.index("id")] == row + 1]
        assert [r["row"] for r in impact["steps"][0].get("rows", [])] == expected


@pytest.mark.parametrize(
    ("function", "expected"), [("range(3)", [0, 1, 2]), ("UNNEST([7,7,NULL])", [7, 7, None])]
)
def test_generated_source_has_no_input_cell(services, function, expected):
    query = f"SELECT v FROM {function} t(v)"
    wt, engine, ctx, data = run_set(services, {}, query)
    assert ctx.db.execute(query).fetchall() == [(v,) for v in expected]
    (definition,) = analyze(query, {})
    assert definition["refs"] == []
    column = engine.column_lineage.describe(wt, "dev", "result", "result", "v")
    assert column["complete"] and column["steps"][0]["kind"] == "computed"
    for i, value in enumerate(expected):
        r = Lineage(engine).explain(wt, "dev", data["result"].id, i, "v")
        assert r["complete"] and r["value"] == value and r["contributions"] == []
        assert function.split("(")[0].upper() in r["calculation"]["formula"]


def test_padded_expansions_report_missing_positions(services):
    query = "SELECT unnest(vals) AS v, unnest([NULL,1]) AS n FROM items ORDER BY id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    assert (
        ctx.db.execute(query.replace("items", qi(data["items"].table))).fetchall()
        == ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    )
    with pytest.raises(Incomplete, match="element positions"):
        analyze(query, SCHEMA)
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "n")
    assert not result["complete"] and "element positions" in result["warnings"][0]
    impact = trace(engine, wt, "dev", data["items"].id, 0)
    assert not impact["complete"] and "element positions" in impact["steps"][0]["warning"]


@pytest.mark.parametrize("function", ["range(4)", "unnest([0,1,2,3])"])
def test_generated_row_feeds_a_materialized_input(services, function):
    wt, engine, _, data = run_set(
        services, {"seq": f"SELECT r FROM {function} r"}, "SELECT r FROM seq WHERE r=2"
    )
    out = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "r")
    (cell,) = out["contributions"]
    assert out["complete"] and (cell["node"], cell["row"], cell["value"]) == ("seq", 2, 2)
    assert not cell["source"]
    origin = Lineage(engine).explain(wt, "dev", cell["dataset"], cell["row"], cell["column"])
    assert (
        origin["complete"] and origin["total"] == 0 and function.split("(")[0].upper() in origin["expression"]
    )
    for row in range(4):
        impact = trace(engine, wt, "dev", data["seq"].id, row)
        assert impact["complete"] and impact["steps"][0]["state"] == ("kept" if row == 2 else "discarded")


@pytest.mark.parametrize(
    ("fields", "column"),
    [
        ("id, UNNEST(vals) AS v, to_json(t) AS j", "j"),
        ("id, r.v, t::VARCHAR AS j", "j"),
        ("* LIKE 'v%', UNNEST(vals) AS u", "vals"),
    ],
)
def test_row_references_and_star_patterns_keep_native_output(services, fields, column):
    join = " CROSS JOIN range(2) r(v)" if "r.v" in fields else ""
    query = f"SELECT {fields} FROM items t{join}"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = ctx.db.execute(query.replace("FROM items", f"FROM {qi(data['items'].table)}")).fetchall()
    rows = ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    assert sorted(map(repr, rows)) == sorted(map(repr, native))
    with pytest.raises(Incomplete, match="Whole-row"):
        analyze(query, SCHEMA)
    assert not Lineage(engine).explain(wt, "dev", data["result"].id, 0, column)["complete"]


def test_expansion_detection_and_generated_sources():
    assert not expanding(parse_query("SELECT T.* FROM items t JOIN other o ON t.id = o.id"))
    assert not expanding(parse_query("SELECT id, (SELECT COLUMNS('^x$') FROM other LIMIT 1) FROM items"))
    assert generated_query("SELECT v FROM range(3) r(v)")
    assert not generated_query("SELECT * FROM range(3) r(v) WHERE v IN (SELECT a FROM read_csv('f.csv'))")
    assert not generated_query("SELECT unnest((SELECT list(a) FROM read_csv('f.csv'))) AS v")


def test_expansion_without_witness_is_incomplete(services):
    wt, engine, _, data = run_set(services, INPUTS, "SELECT id, v FROM items CROSS JOIN range(2) r(v)")
    output = data["result"]
    output.witnesses = {}
    origin = Lineage(engine).explain(wt, "dev", output.id, 0, "id")
    assert not origin["complete"] and "no captured input row" in origin["warnings"][0]
    impact = trace(engine, wt, "dev", data["items"].id, 0)
    assert not impact["complete"] and "no captured input row" in impact["steps"][0]["warning"]
