"""Static origins agree with value contributions without reading or running data."""

import time

import pytest
from helpers import join_run, pipeline

from duckpad.column_analysis import Incomplete, analyze
from duckpad.example import create_example
from duckpad.util import Problem

SCHEMA = {"a": {"id": "INT", "amount": "DOUBLE", "region": "VARCHAR"}, "b": {"id": "INT", "rate": "DOUBLE"}}


@pytest.mark.parametrize(
    ("query", "column", "refs"),
    [
        ("SELECT amount * 2 AS net FROM a WHERE id > 1", "net", [("a", "amount")]),
        ("WITH c(x) AS (SELECT amount * 2 FROM a) SELECT x AS net FROM c", "net", [("a", "amount")]),
        ("SELECT x AS net FROM (SELECT amount * 2 AS x FROM a) q", "net", [("a", "amount")]),
        ("SELECT l.* EXCLUDE(id), r.rate FROM a l JOIN b r ON l.id = r.id", "amount", [("a", "amount")]),
        (
            "SELECT amount AS net FROM a UNION ALL SELECT rate AS net FROM b",
            "net",
            [("a", "amount"), ("b", "rate")],
        ),
        ("SELECT amount AS net FROM a EXCEPT SELECT rate FROM b", "net", [("a", "amount")]),
        ("SELECT (SELECT SUM(rate) FROM b) + amount AS net FROM a", "net", [("b", "rate"), ("a", "amount")]),
    ],
)
def test_scoped_value_inputs(query, column, refs):
    result = next(c for c in analyze(query, SCHEMA) if c["name"] == column)
    assert result["refs"] == refs


def test_selection_columns_are_separate():
    result = analyze(
        "SELECT a.amount * b.rate AS net FROM a JOIN b ON a.id = b.id WHERE a.region = 'South' ORDER BY a.id",
        SCHEMA,
    )[0]
    assert result["refs"] == [("a", "amount"), ("b", "rate")]
    assert {r for s in result["selection"] for r in s["refs"]} == {("a", "id"), ("b", "id"), ("a", "region")}
    result = analyze("SELECT amount FROM a INTERSECT SELECT rate FROM b", SCHEMA)[0]
    assert {r for s in result["selection"] for r in s["refs"]} == {("a", "amount"), ("b", "rate")}
    window = analyze("SELECT SUM(amount) OVER (PARTITION BY region ORDER BY id) AS total FROM a", SCHEMA)[0]
    assert window["refs"] == [("a", "amount")]
    filtered = analyze("SELECT SUM(amount) FILTER (WHERE id > 1) AS total FROM a", SCHEMA)[0]
    assert filtered["refs"] == [("a", "amount")]
    assert filtered["selection"][0]["refs"] == [("a", "id")]
    distinct = analyze("SELECT DISTINCT ON(region) amount FROM a", SCHEMA)[0]
    assert distinct["selection"][0]["refs"] == [("a", "region")]
    ordered = analyze("SELECT ARRAY_AGG(amount ORDER BY id) AS amounts FROM a", SCHEMA)[0]
    assert ordered["refs"] == [("a", "amount")]
    assert ordered["selection"][0]["refs"] == [("a", "id")]
    assert {r for s in window["selection"] for r in s["refs"]} == {("a", "region"), ("a", "id")}
    # ORDER BY an output alias or ordinal is left unqualified by SQLGlot: it names the projection.
    for order in ("net", "1"):
        top = analyze(f"SELECT amount * 2 AS net FROM a ORDER BY {order} DESC LIMIT 3", SCHEMA)[0]
        assert top["selection"][0]["refs"] == [("a", "amount")]


def test_expressions_read_as_written_and_qualify_decides_rows():
    labels = {"a": "orders", "b": "fees"}
    net = analyze(
        "SELECT ROUND(x.amount * (1 - y.rate), 2) AS net FROM a x JOIN b y ON x.id = y.id WHERE region = $r",
        SCHEMA,
        labels,
        {"r": "South"},
    )[0]
    # A column is qualified, by the name of its input, only when two inputs have it.
    assert net["expression"] == "ROUND(amount * (1 - rate), 2)"
    assert [c["expression"] for c in net["selection"]] == ["WHERE region = 'South'", "orders.id = fees.id"]
    kept = analyze(
        "SELECT id FROM a QUALIFY row_number() OVER (PARTITION BY region ORDER BY amount DESC) = 1", SCHEMA
    )[0]
    assert kept["selection"][0]["kind"] == "qualify"
    assert kept["selection"][0]["refs"] == [("a", "region"), ("a", "amount")]


def test_literal_list_element_adds_no_static_input():
    (field,) = analyze("SELECT UNNEST([amount, 1]) FROM a", SCHEMA)
    assert field["refs"] == [("a", "amount")]


def test_only_unchanged_columns_are_carried_through_list_expansion():
    fields = analyze(
        "SELECT id, element FROM a CROSS JOIN UNNEST(amounts) AS u(element) WHERE id > 0",
        {"a": {"id": "INTEGER", "amounts": "INTEGER[]"}},
    )
    assert [(field["name"], field["passthrough"]) for field in fields] == [("id", True), ("element", False)]


def test_unknown_semantics_are_incomplete():
    with pytest.raises(Incomplete):
        analyze("SELECT x.id AS amount FROM (SELECT * FROM a) x QUALIFY amount > 1", SCHEMA)
    with pytest.raises(Incomplete):
        # Two references to the preceding iteration are not a linear recursion.
        analyze(
            "WITH RECURSIVE t(x) AS (SELECT 1 UNION SELECT a.x+b.x FROM t a, t b WHERE a.x<5) SELECT x FROM t",
            {},
        )
    # A table alias column list renames by position: `x.amount` below is `a.id`.
    with pytest.raises(Incomplete):
        analyze("SELECT x.amount AS y FROM a AS x(amount)", SCHEMA)


def test_northstar_origins_cache_and_limits(services, monkeypatch):
    store, projects, catalog, engine = services
    worktree = create_example(projects, catalog)["id"]
    before = engine.column_lineage.describe(worktree, "dev", "report", "report", "net_share")
    assert not before["complete"]
    assert {n for o in before["outputs"] for n in o["run_nodes"]} >= {"orders", "customers", "fees"}
    assert join_run(store, engine.launch(worktree, "dev")["id"])["status"] == "success"
    started = time.monotonic()
    result = engine.column_lineage.describe(worktree, "dev", "report", "report", "net_share")
    assert time.monotonic() - started < 1
    assert result["complete"], result
    assert {s["node"] for s in result["steps"] if s["kind"] == "computed"} == {
        "report::rank",
        "report::summary::metrics",
        "net",
    }
    assert {s["node"] for s in result["steps"] if s["kind"] == "source"} == {"orders", "fees"}
    region = engine.column_lineage.describe(worktree, "dev", "report", "report", "region")
    assert region["complete"]
    assert region["steps"][-1]["node"] == "customers"
    assert any(s["kind"] == "join" for step in region["steps"] for s in step["selection"])
    monkeypatch.setattr(engine.column_lineage, "_build", lambda *args: pytest.fail("Analysis was recomputed"))
    assert engine.column_lineage.describe(worktree, "dev", "report", "report", "net_share") == result


def test_an_export_lists_the_columns_of_its_input(services):
    store, projects, catalog, engine = services
    worktree = create_example(projects, catalog)["id"]
    assert join_run(store, engine.launch(worktree, "dev")["id"])["status"] == "success"
    read = engine.column_lineage.describe(worktree, "dev", "report", "report")["outputs"][0]
    written = engine.column_lineage.describe(worktree, "dev", "export")["outputs"]
    # Like its results, an export shows what it reads, under the name of its input.
    assert [o["port"] for o in written] == ["source"]
    assert [c["name"] for c in written[0]["columns"]] == [c["name"] for c in read["columns"]]
    assert {c["kind"] for c in written[0]["columns"]} == {"carried"}
    share = next(c for c in written[0]["columns"] if c["name"] == "net_share")
    assert share["origin"]["node"] == "report::rank" and share["origin"]["kind"] == "computed"
    result = engine.column_lineage.describe(worktree, "dev", "export", "source", "net_share")
    assert result["complete"], result
    first, second = result["steps"][:2]
    assert (first["node"], first["kind"], first["inputs"][0]["node"]) == ("export", "carried", "report::rank")
    assert (second["node"], second["kind"]) == ("report::rank", "computed")
    assert {s["node"] for s in result["steps"] if s["kind"] == "source"} == {"orders", "fees"}
    # The shared analysis keeps describing outputs only: impact counts are unchanged.
    assert not any(key[0] == "export" for key in engine.column_lineage.analysis(worktree, "dev")[0])
    with pytest.raises(Problem, match="Node or output not found"):
        engine.column_lineage.describe(worktree, "dev", "missing")
    with pytest.raises(Problem, match="Node or output not found"):
        engine.column_lineage.describe(worktree, "dev", "export", "other")


def test_never_run_literal_source_and_earlier_output(services):
    store, projects, _, engine = services
    worktree = projects.create(
        "Static",
        {
            "flow": {"nodes": [{"id": "n"}], "edges": []},
            "templates": {},
            "components": {},
            "node_sql": {
                "nodes/n.sql": "-- @output first\nSELECT 2::INTEGER AS amount;\n-- @output result\nSELECT amount * 3 AS net FROM {{ first }};"
            },
        },
    )["id"]
    result = engine.column_lineage.describe(worktree, "dev", "n", "result", "net")
    assert result["complete"], result
    assert [(s["port"], s["column"]) for s in result["steps"]] == [("result", "net"), ("first", "amount")]
    assert result["steps"][-1]["type"] == "INTEGER"
    assert not store.all("run")


def test_python_stops_at_input_tables(services):
    from test_python_nodes import flow

    store, _, _, engine = services
    worktree = flow(services)["id"]
    assert join_run(store, engine.launch(worktree, "dev")["id"])["status"] == "success"
    result = engine.column_lineage.describe(worktree, "dev", "total", "result", "s")
    assert not result["complete"]
    python = result["steps"][-1]
    assert python["status"] == "python"
    assert not python["inputs"]
    assert python["tables"] == [{"node": "source", "port": "result"}]


def test_environment_and_definition_changes_invalidate_analysis(services):
    from duckpad.bundle import bundle_to_files

    _, projects, catalog, engine = services
    worktree = create_example(projects, catalog)["id"]
    # A literal source is described without data, using the selected variable value.
    snapshot = projects.snapshot(worktree)
    bundle = snapshot["bundle"]
    bundle["flow"]["nodes"].append({"id": "constant", "params": {"factor": {"$var": "factor"}}})
    bundle["variables"]["factor"] = {"type": "number", "default": 2, "environments": {"prod": 7}}
    bundle["node_sql"]["nodes/constant.sql"] = (
        "-- @param factor: number = 2\n-- @output first\nSELECT 1::INTEGER AS x;\n-- @output result\nSELECT x * {{ factor }} AS y FROM {{ first }};"
    )
    projects.write(worktree, snapshot["revision"], bundle_to_files(bundle))
    first = engine.column_lineage.describe(worktree, "dev", "constant", "result", "y")
    assert first["complete"]
    assert "* 2" in first["steps"][0]["expression"]
    prod = engine.column_lineage.describe(worktree, "prod", "constant", "result", "y")
    assert "* 7" in prod["steps"][0]["expression"]
    snapshot = projects.snapshot(worktree)
    snapshot["bundle"]["flow"]["nodes"][-1]["params"]["factor"] = 3
    projects.write(worktree, snapshot["revision"], bundle_to_files(snapshot["bundle"]))
    changed = engine.column_lineage.describe(worktree, "dev", "constant", "result", "y")
    assert "* 3" in changed["steps"][0]["expression"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT value * 2 AS total FROM {{ source }} ORDER BY id",
        "SELECT sum(value) AS total FROM {{ source }}",
        "SELECT value / sum(value) OVER () AS total FROM {{ source }} ORDER BY id",
    ],
)
def test_static_inputs_match_value_contributions(services, tmp_path, query):
    worktree, preview, lineage = pipeline(services, tmp_path, query)
    engine = services[3]
    result = engine.column_lineage.describe(worktree, "dev", preview["node"], preview["port"], "total")
    value = lineage.explain(worktree, "dev", preview["id"], 0, "total")
    assert value["complete"] and result["complete"]
    assert {(r["node"], r["column"]) for r in result["steps"][0]["inputs"]} == {
        (c["node"], c["column"]) for c in value["contributions"]
    }


def test_same_named_join_columns_wait_for_a_run(services):
    _, projects, _, engine = services
    literal = "-- @output result\nSELECT 1 AS id, 2 AS amount;"
    worktree = projects.create(
        "Star join",
        {
            "flow": {
                "nodes": [{"id": "a"}, {"id": "b"}, {"id": "j"}],
                "edges": [
                    {
                        "id": "aj",
                        "source": "a",
                        "source_handle": "result",
                        "target": "j",
                        "target_handle": "a",
                    },
                    {
                        "id": "bj",
                        "source": "b",
                        "source_handle": "result",
                        "target": "j",
                        "target_handle": "b",
                    },
                ],
            },
            "templates": {},
            "components": {},
            "node_sql": {
                "nodes/a.sql": literal,
                "nodes/b.sql": literal,
                "nodes/j.sql": "-- @input a\n-- @input b\n-- @output result\n"
                "SELECT * FROM {{ a }} x JOIN {{ b }} y ON x.id = y.id;",
            },
        },
    )["id"]
    # Stored names of duplicated columns exist only after a run: never guess their origins.
    output = engine.column_lineage.describe(worktree, "dev", "j", "result")["outputs"][0]
    assert (output["status"], output["run_nodes"], output["columns"]) == ("needs_run", ["j"], [])


def test_literal_join_columns_retain_the_inline_values():
    query = "SELECT v.tag FROM items i JOIN (VALUES (7,'seven'),(9,'nine')) v(k,tag) ON i.k=v.k"
    (tag,) = analyze(query, {"items": {"k": "INT"}})
    assert tag["refs"] == []
    join, values = tag["selection"]
    assert join["refs"] == [("items", "k")]
    assert values["kind"] == "values" and values["refs"] == []
    assert "'seven'" in values["expression"] and "'nine'" in values["expression"]
