"""Basic SELECT clauses in the free-SQL inventory, checked against DuckDB."""

import pytest
from test_set_lineage import run_set

from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import qi

INPUTS = {"items": "SELECT * FROM (VALUES (1,7),(2,7),(3,9)) t(id,k)"}


# Each returned v maps to the specified input occurrences independently of Duckpad.
@pytest.mark.parametrize(
    ("query", "column", "members"),
    [
        ("SELECT id + 10 AS v FROM items ORDER BY id", "id", {11: [0], 12: [1], 13: [2]}),
        ("SELECT id AS v FROM items WHERE k=7 ORDER BY id DESC", "id", {1: [0], 2: [1]}),
        ("SELECT id AS v FROM items ORDER BY id DESC LIMIT 1 OFFSET 1", "id", {2: [1]}),
        ("SELECT DISTINCT k AS v FROM items ORDER BY v", "k", {7: [0, 1], 9: [2]}),
        ("SELECT sum(id) AS v FROM items GROUP BY k HAVING count(*)>1", "id", {3: [0, 1]}),
        (
            "SELECT id AS v FROM items USING SAMPLE reservoir(2 ROWS) REPEATABLE (7)",
            "id",
            {1: [0], 2: [1], 3: [2]},
        ),
    ],
)
def test_basic_select_matrix(services, query, column, members):
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    output = data["result"]
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    rows = ctx.db.execute(native).fetchall()
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in ctx.db.execute("DESCRIBE " + native).fetchall()
    ]
    assert ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall() == rows
    static = engine.column_lineage.describe(wt, "dev", "result", "result", "v")
    assert static["complete"]
    root = next(step for step in static["steps"] if step["id"] == static["root"])
    assert [ref["column"] for ref in root["inputs"]] == [column]
    lineage = Lineage(engine)
    for row, (v,) in enumerate(rows):
        result = lineage.explain(wt, "dev", output.id, row, "v")
        assert result["complete"], result
        assert sorted((c["row"], c["column"]) for c in result["contributions"]) == [
            (i, column) for i in members[v]
        ]
    for i in range(3):
        expected = [n for n, (v,) in enumerate(rows) if i in members[v]]
        impact = trace(engine, wt, "dev", data["items"].id, i)
        assert impact["complete"], impact
        assert [r["row"] for r in impact["steps"][0].get("rows", [])] == expected


@pytest.mark.parametrize("kind", ["INNER", "LEFT", "RIGHT", "FULL", "CROSS", "ASOF LEFT", "POSITIONAL"])
def test_join_matrix(services, kind):
    condition = (
        ""
        if kind in {"CROSS", "POSITIONAL"}
        else (" ON a.id>=b.id" if kind == "ASOF LEFT" else " ON a.id=b.id")
    )
    query = (
        "SELECT a.id AS x, b.id AS y FROM lhs a " + kind + " JOIN {{ rhs }} b" + condition + " ORDER BY x,y"
    )
    inputs = dict.fromkeys(("lhs", "rhs"), INPUTS["items"])
    if kind in {"LEFT", "ASOF LEFT", "FULL"}:
        inputs["rhs"] = "SELECT * FROM (VALUES (1),(3)) t(id)"
    if kind in {"RIGHT", "FULL"}:
        inputs["lhs"] = "SELECT * FROM (VALUES (1),(2)) t(id)"
    wt, engine, ctx, data = run_set(services, inputs, query)
    native = query.replace("FROM lhs", "FROM " + qi(data["lhs"].table)).replace(
        "{{ rhs }}", qi(data["rhs"].table)
    )
    rows = ctx.db.execute(native).fetchall()
    output = data["result"]
    assert ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall() == rows
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in ctx.db.execute("DESCRIBE " + native).fetchall()
    ]
    lineage = Lineage(engine)
    for index, (side, column) in enumerate((("lhs", "x"), ("rhs", "y"))):
        static = engine.column_lineage.describe(wt, "dev", "result", "result", column)
        assert static["complete"], static
        root = next(step for step in static["steps"] if step["id"] == static["root"])
        assert [(ref["node"], ref["column"]) for ref in root["inputs"]] == [(side, "id")]
        ids = [r[0] for r in ctx.db.execute(f"SELECT id FROM {qi(data[side].table)}").fetchall()]
        for row, pair in enumerate(rows):
            result = lineage.explain(wt, "dev", output.id, row, column)
            assert result["complete"], result
            expected = [(side, ids.index(pair[index]))] if pair[index] is not None else []
            assert [(c["node"], c["row"]) for c in result["contributions"]] == expected
        for i, v in enumerate(ids):
            impact = trace(engine, wt, "dev", data[side].id, i)
            assert impact["complete"], impact
            assert [r["row"] for r in impact["steps"][0]["rows"]] == [
                j for j, p in enumerate(rows) if p[index] == v
            ]


def test_distinct_on_records_the_winning_occurrence(services):
    query = "SELECT DISTINCT ON (k) k AS v FROM items ORDER BY k,id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    assert (
        ctx.db.execute(native).fetchall()
        == ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    )
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "v")
    assert result["complete"] and [c["row"] for c in result["contributions"]] == [0]
    impact = trace(engine, wt, "dev", data["items"].id, 1)
    assert impact["complete"] and impact["steps"][0]["state"] == "discarded"
    assert engine.column_lineage.describe(wt, "dev", "result", "result", "v")["complete"]


def test_values_relation_is_a_source(services):
    query = "SELECT id AS v FROM items WHERE k=7"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = ctx.db.execute(INPUTS["items"]).fetchall()
    source = data["items"]
    assert ctx.db.execute(f"SELECT * FROM {qi(source.table)}").fetchall() == native
    for i, (identifier, key) in enumerate(native):
        r = Lineage(engine).explain(wt, "dev", source.id, i, "id")
        assert r["complete"] and r["kind"] == "source" and r["value"] == identifier
        impact = trace(engine, wt, "dev", source.id, i)
        assert impact["complete"] and impact["steps"][0]["state"] == ("kept" if key == 7 else "discarded")
    column = engine.column_lineage.describe(wt, "dev", "items", "result", "id")
    assert column["complete"] and column["steps"][0]["kind"] == "source"


def test_correlated_lateral_projection_follows_its_outer_occurrence(services):
    query = "SELECT l.v FROM items a CROSS JOIN LATERAL (SELECT a.k+1 AS v) l ORDER BY a.id"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    assert (
        ctx.db.execute(native).fetchall()
        == ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    )
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "v")
    assert result["complete"] and [(c["row"], c["column"]) for c in result["contributions"]] == [(0, "k")]
    impact = trace(engine, wt, "dev", data["items"].id, 0)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [0]
    assert engine.column_lineage.describe(wt, "dev", "result", "result", "v")["complete"]


def test_published_inventory_totals_match_the_construct_matrices():
    """Recount successes from the dimension cells, including partial and legacy cases."""
    import re
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[1] / "docs" / "LINEAGE.md").read_text()
    inventory = doc.split("### Free SQL coverage by construct", 1)[1]
    summary = inventory.split("| Executable inventory", 1)[1].split("\n\n", 1)[0].splitlines()[2:]
    sections = {
        heading.lower().replace(" ", "-"): body
        for heading, body in re.findall(
            r"^#{3,4} ([^\n]+)\n(.*?)(?=^#|\Z)", inventory, re.MULTILINE | re.DOTALL
        )
    }
    totals = [0, 0, 0, 0]
    for row in summary[:-1]:
        name, *numbers = row.strip("|").split("|")
        anchor = re.search(r"\(#([\w-]+)\)", name)[1]
        table = sections[anchor].split("\n|", 1)[1].split("\n\n", 1)[0]
        counts = [0, 0, 0, 0]
        for case in table.splitlines()[2:]:
            label, *cells = (item.strip() for item in case.strip("|").split("|"))
            if label.startswith("**"):
                continue
            weight = int(match[1]) if (match := re.search(r"\((\d+) cases\)", label)) else 1
            counts[0] += weight
            for index, cell in enumerate(cells, start=1):
                if not cell.startswith("Incomplete"):
                    counts[index] += weight
        assert counts == list(map(int, numbers)), name
        totals = [a + b for a, b in zip(totals, counts, strict=True)]
    cases, *dimensions = totals
    for successes in dimensions:
        assert f"{successes}/{cases} ({round(100 * successes / cases, 2):g}%)" in summary[-1]


def test_sampled_aggregate_needs_the_sample_members(services):
    query = "SELECT sum(id) AS v FROM items USING SAMPLE reservoir(2 ROWS) REPEATABLE (7)"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    assert (
        ctx.db.execute(native).fetchall()
        == ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    )
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "v")
    assert not result["complete"] and "sample" in result["warnings"][0]
    impact = trace(engine, wt, "dev", data["items"].id, 0)
    assert not impact["complete"] and "sample" in impact["steps"][0]["warning"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT generate_subscripts(l, 1) AS i, id FROM items LIMIT 10",
        "SELECT regexp_split_to_table(s, ',') AS p, id FROM items USING SAMPLE 100 PERCENT (bernoulli)",
    ],
)
def test_empty_macro_expansion_is_not_a_page_or_sample_rejection(services, query):
    inputs = {"items": "SELECT * FROM (VALUES (1,'a,b',[1,2]),(2,NULL,[])) t(id,s,l)"}
    wt, engine, ctx, data = run_set(services, inputs, query)
    assert ctx.db.execute(f"SELECT count(*) FROM {qi(data['result'].table)}").fetchone() == (2,)
    # The second row expands to nothing: neither the page nor the sample dropped it.
    impact = trace(engine, wt, "dev", data["items"].id, 1)
    assert not impact["complete"], impact


def test_page_rejection_names_the_offset(services):
    inputs = {"items": "SELECT * FROM (VALUES (1),(2),(3),(4)) t(id)"}
    wt, engine, _, data = run_set(services, inputs, "SELECT id FROM items ORDER BY id LIMIT 2 OFFSET 1")
    # The first row is skipped by OFFSET, not by LIMIT.
    step = trace(engine, wt, "dev", data["items"].id, 0)["steps"][-1]
    assert step["state"] == "discarded"
    assert step["reason"]["condition"] == "LIMIT 2 OFFSET 1", step


def test_metadata_is_outside_cell_lineage_in_every_dimension(services):
    wt, engine, _, data = run_set(services, INPUTS, "SELECT * FROM (DESCRIBE {{ items }})")
    column = data["result"].columns[0]["name"]
    for response in (
        Lineage(engine).explain(wt, "dev", data["result"].id, 0, column),
        trace(engine, wt, "dev", data["items"].id, 0),
        engine.column_lineage.describe(wt, "dev", "result", "result", column),
    ):
        assert not response["complete"]
        assert response["coverage_category"] == "outside_cell_lineage"
        assert response["coverage_message"]
