"""Both directions of a correlated relation, including indistinguishable occurrences."""

import json
from collections import Counter

import pytest
from test_set_lineage import run_set

from duckpad.lineage import Lineage
from duckpad.materialize import plan_materialization
from duckpad.row_impact import trace
from duckpad.util import qi

INPUTS = {
    "items": "SELECT * FROM (VALUES (1,1),(1,1),(2,2),(3,NULL),(4,9)) t(id,k)",
    "others": "SELECT * FROM (VALUES (1,4),(1,4),(1,4),(1,8),(2,NULL),(3,7),(NULL,1)) t(k,v)",
}


@pytest.mark.parametrize("kind", ["page", "left", "aggregate", "unlimited"])
def test_lateral_occurrences(services, kind):
    page = "SELECT v FROM others b WHERE b.k=a.k ORDER BY v LIMIT 2"
    queries = {
        "page": f"SELECT a.id,l.v FROM items a, LATERAL ({page}) l",
        "left": f"SELECT a.id,l.v FROM items a LEFT JOIN LATERAL ({page}) l ON TRUE ORDER BY v DESC,a.id",
        "aggregate": "SELECT a.id,l.v FROM items a CROSS JOIN LATERAL "
        "(SELECT sum(b.v) AS v FROM others b WHERE b.k<a.k) l ORDER BY a.id",
        "unlimited": "SELECT a.id,l.v FROM items a CROSS JOIN LATERAL "
        "(SELECT v FROM others b WHERE b.k=a.k) l ORDER BY l.v DESC,a.id",
    }
    query = queries[kind]
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    db, output = ctx.db, data["result"]
    native = query.replace("FROM items", "FROM " + qi(data["items"].table)).replace(
        "FROM others", "FROM " + qi(data["others"].table)
    )
    deps = {data[n].table: data[n] for n in INPUTS}
    plan = plan_materialization(db, {"sql": native, "table": "planned", "bindings": {}}, deps)

    def joins(query):
        profile = json.loads(db.execute("EXPLAIN (FORMAT JSON) " + query).fetchone()[1])

        def operators(node):
            yield node["name"]
            for child in node["children"]:
                yield from operators(child)

        return Counter(name for root in profile for name in operators(root) if "JOIN" in name)

    native_joins = joins(native)
    assert "HASH_JOIN" in native_joins
    assert joins(plan["query"]) == native_joins
    actual = db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    expected = db.execute(native).fetchall()
    assert Counter(actual) == Counter(expected)
    if kind != "page":
        assert actual == expected
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in db.execute("DESCRIBE " + native).fetchall()
    ]
    assert len(output.witnesses) == 1
    hidden = output.witnesses["a"]["column"]
    schema = db.execute(f"DESCRIBE {qi(output.relation)}").fetchall()
    assert [(r[0], r[1]) for r in schema[len(output.columns) :]] == [(hidden, "INTEGER")]
    # Independent row-number oracle. Ties in DuckDB's page are broken by the
    # source occurrence. Equal projected outputs retain their multiplicity.
    selected = {
        "page": [[0, 1], [0, 1], [4], [], []],
        "left": [[0, 1], [0, 1], [4], [None], [None]],
        "unlimited": [[3, 0, 1, 2], [3, 0, 1, 2], [4], [], []],
    }
    matches = [[], [], [0, 1, 2, 3], [], [0, 1, 2, 3, 4, 5]]
    consumed = Counter()
    impacts = {name: [[] for _ in range(data[name].count)] for name in INPUTS}
    origins = Lineage(engine)
    for index, (outer,) in enumerate(
        db.execute(f"SELECT {qi(hidden)} FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    ):
        if kind == "aggregate":
            members = matches[outer]
        else:
            member = selected[kind][outer][consumed[outer]]
            members = [] if member is None else [member]
        consumed[outer] += 1
        impacts["items"][outer].append(index)
        for member in members:
            impacts["others"][member].append(index)
        for column, refs in (
            ("id", [("items", outer, "id")]),
            ("v", [("others", m, "v") for m in members if kind != "aggregate" or m != 4]),
        ):
            result = origins.explain(wt, "dev", output.id, index, column, page_size=100)
            assert result["complete"], result
            assert sorted((c["node"], c["row"], c["column"]) for c in result["contributions"]) == refs
            assert {c["row"] for c in result["context"] if c["node"] == "others"} == set(members)
    assert [consumed[i] for i in range(5)] == (
        [1] * 5 if kind == "aggregate" else [len(m) for m in selected[kind]]
    )
    for name, rows in impacts.items():
        for i, expected in enumerate(rows):
            result = trace(engine, wt, "dev", data[name].id, i)
            assert result["complete"], result
            assert [r["row"] for r in result["steps"][0].get("rows", [])] == expected
    for column, node in (("id", "items"), ("v", "others")):
        result = engine.column_lineage.describe(wt, "dev", "result", "result", column)
        assert result["complete"], result
        root = next(step for step in result["steps"] if step["id"] == result["root"])
        assert [(r["node"], r["column"]) for r in root["inputs"]] == [(node, column)]


def test_left_lateral_outer_expression_is_null_only_on_padding(services):
    query = (
        "SELECT l.x FROM items a LEFT JOIN LATERAL "
        "(SELECT a.id AS x FROM others b WHERE b.k=a.k ORDER BY b.v LIMIT 1) l ON TRUE ORDER BY a.id"
    )
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    assert ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall() == [
        (1,),
        (1,),
        (2,),
        (None,),
        (None,),
    ]
    for i in range(5):
        result = Lineage(engine).explain(wt, "dev", output.id, i, "x")
        assert result["complete"], result
        assert [(c["node"], c["row"], c["column"]) for c in result["contributions"]] == (
            [("items", i, "id")] if i < 3 else []
        )


@pytest.mark.parametrize("function", ["count(*)", "count()"])
def test_lateral_count_rows_includes_null_members(services, function):
    query = f"SELECT l.n FROM items a, LATERAL (SELECT {function} AS n FROM others b WHERE b.k=a.k) l ORDER BY a.id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    assert ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall() == [(4,), (4,), (1,), (0,), (0,)]
    result = Lineage(engine).explain(wt, "dev", output.id, 2, "n")
    assert result["complete"] and [(c["node"], c["row"]) for c in result["contributions"]] == [("others", 4)]


def test_lateral_equal_results_keep_their_own_occurrence(services):
    # -0.0 and 0.0 compare equal; each output must still open the inner row it shows.
    inputs = {
        "items": "SELECT * FROM (VALUES (1,1)) t(id,k)",
        "others": "SELECT * FROM (VALUES (1,'-0.0'::DOUBLE,2),(1,0.0::DOUBLE,1)) t(k,v,w)",
    }
    query = "SELECT a.id,l.v FROM items a, LATERAL (SELECT v,w FROM others b WHERE b.k=a.k) l ORDER BY l.w"
    wt, engine, ctx, data = run_set(services, inputs, query)
    output = data["result"]
    assert [str(r[1]) for r in ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()] == [
        "0.0",
        "-0.0",
    ]
    for index, inner in enumerate([1, 0]):
        result = Lineage(engine).explain(wt, "dev", output.id, index, "v")
        assert result["complete"], result
        assert [(c["node"], c["row"]) for c in result["contributions"]] == [("others", inner)]
        impact = trace(engine, wt, "dev", data["others"].id, inner)
        assert [r["row"] for r in impact["steps"][0]["rows"]] == [index]


def test_lateral_output_named_rowid_is_traced_like_any_column(services):
    # Storage renames a user column called rowid; a hand-built key must not read the physical rowid.
    page = "SELECT v FROM others b WHERE b.k=a.k ORDER BY v LIMIT 2"
    results = {}
    for name in ("xid", "rowid"):
        wt, engine, ctx, data = run_set(
            services, INPUTS, f"SELECT a.id AS {name},l.v FROM items a, LATERAL ({page}) l"
        )
        output = data["result"]
        public = ", ".join(qi(output.stored(c["name"])) for c in output.columns)
        rows = ctx.db.execute(f"SELECT {public} FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        origins = Counter()
        for index, values in enumerate(rows):
            result = Lineage(engine).explain(wt, "dev", output.id, index, "v", page_size=100)
            refs = tuple(sorted((c["node"], c["row"]) for c in result["contributions"]))
            origins[values, result["complete"], refs] += 1
        impacts = {}
        for node in INPUTS:
            for i in range(data[node].count):
                result = trace(engine, wt, "dev", data[node].id, i)
                step = result["steps"][0]
                reached = Counter(rows[r["row"]] for r in step.get("rows", []))
                impacts[node, i] = (result["complete"], step["state"], reached)
        results[name] = origins, impacts
    origins, impacts = results["xid"]
    assert all(complete for _, complete, _ in origins)
    assert impacts["others", 0][1] == "duplicated"
    assert results["rowid"][1] == impacts
    assert results["rowid"][0] == origins
