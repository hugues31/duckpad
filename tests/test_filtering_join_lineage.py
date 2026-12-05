"""DuckDB result and occurrence oracles for the SEMI/ANTI lineage matrix."""

import pytest
from test_set_lineage import run_set

from duckpad.column_analysis import analyze
from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import qi

INPUTS = {
    "lhs": "SELECT * FROM (VALUES (7,2,1),(7,2,2),(9,2,3),(NULL,2,4)) t(k,v,seq)",
    "rhs": "SELECT * FROM (VALUES (7),(7),(8),(NULL)) t(k)",
}


@pytest.mark.parametrize("kind", ["SEMI", "ANTI"])
@pytest.mark.parametrize(
    "predicate", ["USING(k)", "ON a.k IS NOT DISTINCT FROM b.k", "ON a.k < b.k", "NATURAL"]
)
def test_filtering_join_matrix(services, kind, predicate):
    join = f"NATURAL {kind} JOIN rhs b" if predicate == "NATURAL" else f"{kind} JOIN rhs b {predicate}"
    query = f"SELECT a.v FROM lhs a {join} ORDER BY a.seq"
    worktree, engine, ctx, data = run_set(services, INPUTS, query.replace("JOIN rhs", "JOIN {{ rhs }}"))
    output = data["result"]
    db = ctx.db
    for name in INPUTS:
        db.execute(f"CREATE VIEW {name} AS SELECT * FROM {qi(data[name].table)}")
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in db.execute("DESCRIBE " + query).fetchall()
    ]
    assert (
        db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
        == db.execute(query).fetchall()
    )
    # Enumerate native true pairs with independent occurrence IDs. Duplicated
    # public values must neither collapse left occurrences nor multiply them.
    pair_predicate = "USING(k)" if predicate == "NATURAL" else predicate
    pairs = db.execute(
        f"SELECT a.i, b.j FROM (SELECT *, row_number() OVER ()-1 AS i FROM lhs) a "
        f"JOIN (SELECT *, row_number() OVER ()-1 AS j FROM rhs) b {pair_predicate} ORDER BY 1,2"
    ).fetchall()
    left = [i for i in range(4) if any(left_row == i for left_row, _ in pairs) == (kind == "SEMI")]
    lineage = Lineage(engine)
    (definition,) = analyze(query, {"lhs": {"k": "INT", "v": "INT", "seq": "INT"}, "rhs": {"k": "INT"}})
    assert definition["refs"] == [("lhs", "v")]
    selection = next(s for s in definition["selection"] if s["kind"] == "join")
    assert kind in selection["expression"] and set(selection["refs"]) == {("lhs", "k"), ("rhs", "k")}
    assert set(output.witnesses) == {"a"}
    for row, i in enumerate(left):
        result = lineage.explain(worktree, "dev", output.id, row, "v", page_size=100)
        assert result["complete"], result
        (cell,) = result["contributions"]
        assert (cell["node"], cell["row"], cell["column"]) == ("lhs", i, "v")
        compared = [r for left_row, r in pairs if left_row == i] if kind == "SEMI" else range(4)
        expected = {("lhs", i, "k")} | {("rhs", r, "k") for r in compared}
        assert {(c["node"], c["row"], c["column"]) for c in result["context"]} == expected
        context = lineage.explain(worktree, "dev", output.id, row, "v", context_values=True, page_size=1)
        assert context["total"] == len(expected)
    for name in INPUTS:
        for i in range(4):
            result = trace(engine, worktree, "dev", data[name].id, i)
            assert result["complete"], result
            (step,) = result["steps"]
            rows = [
                j
                for j, left_row in enumerate(left)
                if (left_row == i if name == "lhs" else (left_row, i) in pairs)
            ]
            assert [r["row"] for r in step.get("rows", [])] == rows
            if rows:
                assert step["conditions"][0]["result"]
            else:
                assert step["state"] == "discarded" and kind in step["reason"]["condition"]
                if name == "rhs" and kind == "ANTI" and any(r == i for _, r in pairs):
                    assert "excludes" in result["verdict"]


def test_pre_witness_generation_keeps_native_value_and_reports_missing_identity(services):
    query = "SELECT a.v FROM lhs a SEMI JOIN rhs b USING(k)"
    worktree, engine, context, data = run_set(services, INPUTS, query.replace("JOIN rhs", "JOIN {{ rhs }}"))
    output = data["result"]
    native = query.replace("FROM lhs ", f"FROM {qi(data['lhs'].table)} ").replace(
        "JOIN rhs ", f"JOIN {qi(data['rhs'].table)} "
    )
    assert context.db.execute(native).fetchall() == [(2,), (2,)]
    (definition,) = analyze(query, {"lhs": {"k": "INT", "v": "INT"}, "rhs": {"k": "INT"}})
    assert definition["refs"] == [("lhs", "v")]
    output.witnesses = {}
    result = Lineage(engine).explain(worktree, "dev", output.id, 0, "v")
    assert result["value"] == 2 and not result["complete"]
    assert "no captured left row identity" in result["warnings"][0]
    for name in INPUTS:
        impact = trace(engine, worktree, "dev", data[name].id, 0)
        assert not impact["complete"] and "no captured left row identity" in impact["steps"][0]["warning"]


def test_filtering_join_inside_cte_follows_the_comparison_role(services):
    query = (
        "WITH kept AS (SELECT a.* FROM lhs a SEMI JOIN {{ rhs }} b USING(k)) SELECT v FROM kept ORDER BY seq"
    )
    worktree, engine, _, data = run_set(services, INPUTS, query)
    impact = trace(engine, worktree, "dev", data["rhs"].id, 1)
    assert impact["complete"] and [r["row"] for r in impact["steps"][0]["rows"]] == [0, 1]


def test_empty_comparison_and_outer_filter_are_distinct(services):
    inputs = INPUTS | {"rhs": "SELECT 0 AS k WHERE FALSE"}
    query = "SELECT a.v FROM lhs a ANTI JOIN {{ rhs }} b USING(k) WHERE a.seq>2 ORDER BY a.seq LIMIT 1"
    worktree, engine, _, data = run_set(services, inputs, query)
    assert data["result"].count == 1
    result = Lineage(engine).explain(worktree, "dev", data["result"].id, 0, "v")
    assert result["complete"] and result["contributions"][0]["row"] == 2
    assert {c["node"] for c in result["context"]} == {"lhs"}
    for i, kind in [(0, "where"), (3, "filtering_join")]:
        result = trace(engine, worktree, "dev", data["lhs"].id, i)
        assert result["complete"] and result["steps"][0]["reason"]["kind"] == kind
