"""DuckDB result and occurrence oracles for table functions and expanding projections."""

import duckdb
import pytest
from test_set_lineage import run_set
from test_trace import materialize

from duckpad.column_analysis import analyze
from duckpad.datasets import Context
from duckpad.lineage import Lineage
from duckpad.materialize import plan_materialization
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


def test_padded_expansions_distinguish_nulls_and_empty_lists(services):
    query = "SELECT id, unnest(vals) AS v, unnest([NULL,1]) AS n FROM items ORDER BY id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    witness = output.witnesses["input"]
    assert (
        dict(row[:2] for row in ctx.db.execute(f"DESCRIBE {qi(output.relation)}").fetchall())[
            witness["position"]
        ]
        == "SMALLINT"
    )
    native = ctx.db.execute(query.replace("items", qi(data["items"].table))).fetchall()
    assert native == ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    for i, (identifier, _, _) in enumerate(native):
        pos = sum(1 for r in native[: i + 1] if r[0] == identifier)
        padded = pos > {1: 3, 2: 1, 3: 0, 4: 0}[identifier]
        result = Lineage(engine).explain(wt, "dev", output.id, i, "v")
        assert result["complete"], result
        assert [(c["row"], c["column"]) for c in result["contributions"]] == (
            [] if padded else [(identifier - 1, "vals")]
        )
        assert ("padding" in result["calculation"]["elements"][0]) == padded
    assert analyze(query, SCHEMA)[1]["refs"] == [("items", "vals")]
    del witness["position"]
    legacy = Lineage(engine).explain(wt, "dev", output.id, 0, "v")
    assert not legacy["complete"] and "element positions" in legacy["warnings"][0]


@pytest.mark.parametrize(
    ("expression", "nested"),
    [
        ("[id,id+1,vals[1]]", False),
        ("[coalesce(id,vals[2]),id+1,vals[1]]", False),
        ("[[id,id+1],[vals[1]]]", True),
    ],
)
def test_assembled_list_follows_only_the_selected_cell(services, expression, nested):
    recursive = ", recursive := true" if nested else ""
    query = f"SELECT id, unnest({expression}{recursive}) AS v FROM items ORDER BY id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = ctx.db.execute(query.replace("items", qi(data["items"].table))).fetchall()
    assert native == ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    for i, (identifier, _) in enumerate(native):
        result = Lineage(engine).explain(wt, "dev", output.id, i, "v")
        assert result["complete"], result
        assert [(c["row"], c["column"]) for c in result["contributions"]] == [
            (identifier - 1, "vals" if i % 3 == 2 else "id")
        ]
        if nested:
            assert result["calculation"]["elements"] == [{"path": ([1, 1], [1, 2], [2, 1])[i % 3]}]
    assert set(analyze(query, SCHEMA)[1]["refs"]) == {("items", "id"), ("items", "vals")}
    step = trace(engine, wt, "dev", data["items"].id, 1, page_size=2)["steps"][0]
    assert step["total"] == 3 and len(step["rows"]) == 2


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
    refs = {("items", n) for n in SCHEMA["items"]} if column == "j" else {("items", "vals")}
    static = analyze(query, SCHEMA, output_names=[c["name"] for c in data["result"].columns])
    assert set(next(f["refs"] for f in static if f["name"] == column)) == refs
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, column)
    assert result["complete"], result
    assert {(c["node"], c["column"]) for c in result["contributions"]} == refs
    assert trace(engine, wt, "dev", data["items"].id, 0)["complete"]


@pytest.mark.parametrize(("size", "width"), [(32767, "SMALLINT"), (32768, "INTEGER")])
def test_position_width_depends_on_longest_list(size, width):
    with duckdb.connect(config={"threads": 1}) as db:
        ctx = Context("worktree", "dev", db)
        materialize(ctx, "items", f"SELECT range({size}) AS vals", source=True)
        for name, query in [
            ("single", "SELECT unnest(vals) AS v FROM items"),
            ("zipped", "SELECT unnest(vals) AS v, unnest([NULL]) AS other FROM items"),
        ]:
            out = materialize(ctx, name, query)
            assert out.count == size
            witness = out.witnesses["input"]
            if name == "single":
                assert "position" not in witness
            else:
                position = qi(witness["position"])
                assert db.execute(
                    f"SELECT max({position}), typeof(max({position})) FROM {qi(out.relation)}"
                ).fetchone() == (size, width)


@pytest.mark.parametrize("expression", ["list_concat(vals,[id])", "array_append(vals,id)"])
def test_concatenated_lists_follow_only_the_selected_operand(services, expression):
    query = f"SELECT id, unnest({expression}) AS v FROM items ORDER BY id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = ctx.db.execute(query.replace("items", qi(data["items"].table))).fetchall()
    assert native == ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    for i, (identifier, _) in enumerate(native):
        final = i + 1 == len(native) or native[i + 1][0] != identifier
        out = Lineage(engine).explain(wt, "dev", data["result"].id, i, "v")
        assert out["complete"]
        assert [(c["row"], c["column"]) for c in out["contributions"]] == [
            (identifier - 1, "id" if final else "vals")
        ]
    assert set(analyze(query, SCHEMA)[1]["refs"]) == {("items", "id"), ("items", "vals")}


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


@pytest.mark.parametrize(
    "fields",
    [
        "COLUMNS(lambda c: c IN ('v','k'))",
        "coalesce(*COLUMNS(['k','v'])) AS c",
        "min(COLUMNS(* EXCLUDE (x)))",
    ],
)
def test_name_binding_adds_no_private_column_or_runtime_projection(fields):
    with duckdb.connect(config={"threads": 1}) as db:
        ctx = Context("worktree", "dev", db)
        source = materialize(ctx, "items", "SELECT 1 AS k, 2 AS v, 3 AS x", source=True)
        query = f"SELECT {fields} FROM items"
        plan = plan_materialization(db, {"sql": query, "table": "output", "bindings": {}}, {"items": source})
        assert plan["query"] == query
        assert all(w["column"] == "rowid" for w in plan["witnesses"].values())


@pytest.mark.parametrize("fields", ["u.x", "u.pos, u.x"])
def test_table_function_assembled_list_records_native_ordinality(services, fields):
    offset = " WITH ORDINALITY" if "pos" in fields else ""
    columns = "(x,pos)" if offset else "(x)"
    query = f"SELECT id, {fields} FROM items i, unnest([id, vals[1]]){offset} u{columns} ORDER BY id, x"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = ctx.db.execute(query.replace("FROM items", f"FROM {qi(data['items'].table)}")).fetchall()
    assert native == ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    for i, record in enumerate(native):
        identifier, value = record[0], record[-1]
        r = Lineage(engine).explain(wt, "dev", output.id, i, "x")
        assert r["complete"], r
        assert [(c["row"], c["column"]) for c in r["contributions"]] == [
            (identifier - 1, "id" if value == identifier else "vals")
        ]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT i.id, t.x FROM items i, unnest(i.vals) t(x)",
        "SELECT to_json(i) AS j, t.x FROM items i, unnest(i.vals) t(x) WHERE t.x > 0",
    ],
)
def test_unsplit_comma_expansion_impact_has_no_join_condition(services, query):
    wt, engine, _, data = run_set(services, INPUTS, query)
    step = trace(engine, wt, "dev", data["items"].id, 0)["steps"][0]
    assert step["state"] in ("duplicated", "unknown"), step
    assert "conditions" not in step


@pytest.mark.parametrize(
    "query",
    [
        "SELECT DISTINCT ON (k) COLUMNS(['id', 'k']) FROM items i",
        "SELECT COLUMNS(['id', 'k']) FROM items QUALIFY row_number() OVER (PARTITION BY k) = 1",
        "SELECT COLUMNS(['id', 'k']), row_number() OVER (ORDER BY k DESC) AS rn FROM items i",
    ],
)
def test_reordered_selector_rows_never_reuse_input_rowids(services, query):
    inputs = {"items": "SELECT * FROM (VALUES (1, 18), (2, NULL), (3, 38), (4, 48), (5, 18)) t(id, k)"}
    wt, engine, ctx, data = run_set(services, inputs, query)
    rows = ctx.db.execute(f"SELECT id FROM {qi(data['result'].table)}").fetchall()
    for i, (identifier,) in enumerate(rows):
        result = Lineage(engine).explain(wt, "dev", data["result"].id, i, "id")
        if result["complete"]:
            assert [(c["row"], c["column"]) for c in result["contributions"]] == [(identifier - 1, "id")]
    for row in range(5):
        step = trace(engine, wt, "dev", data["items"].id, row)["steps"][0]
        if step["state"] in ("kept", "duplicated"):
            assert all(r["values"][0] == row + 1 for r in step["rows"]), step


@pytest.mark.parametrize("fields", ["* LIKE 'v%'", "* NOT LIKE 's%'", "id, * SIMILAR TO 'v.*'"])
def test_star_patterns_follow_the_selected_cell(services, fields):
    wt, engine, _, data = run_set(services, INPUTS, f"SELECT {fields} FROM items ")
    for row in range(4):
        result = Lineage(engine).explain(wt, "dev", data["result"].id, row, "vals")
        assert result["complete"], result
        assert [(c["row"], c["column"]) for c in result["contributions"]] == [(row, "vals")]
    assert trace(engine, wt, "dev", data["items"].id, 1)["steps"][0]["rows"][0]["row"] == 1
