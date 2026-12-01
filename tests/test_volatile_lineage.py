"""DuckDB oracles for the values actually drawn by a scalar projection."""

from uuid import UUID

import pytest
from test_set_lineage import run_set

from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import clean, qi

INPUTS = {"items": "SELECT * FROM (VALUES (1,7),(2,7),(3,9)) t(id,k)"}
CLOCKS = (
    "now()",
    "CURRENT_TIMESTAMP",
    "get_current_timestamp()",
    "transaction_timestamp()",
    "CURRENT_DATE",
    "today()",
    "CURRENT_TIME",
    "get_current_time()",
    "LOCALTIME",
    "current_localtime()",
    "LOCALTIMESTAMP",
    "current_localtimestamp()",
)


def test_volatile_projection_matrix(services):
    fields = {
        "r": "random()",
        "token": "uuid()",
        "other": "gen_random_uuid()",
        "v4": "uuidv4()",
        "v7": "uuidv7()",
        **{f"t{i}": name for i, name in enumerate(CLOCKS)},
        "mixed": "k + random() - random()",
        "RowID": "random()",
        "id": "id",
    }
    query = (
        "SELECT "
        + ", ".join(f"{e} AS {qi(n)}" for n, e in fields.items())
        + " FROM items WHERE id<3 ORDER BY id DESC"
    )
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    source, output = data["items"], data["result"]
    native = query.replace("FROM items", f"FROM {qi(source.table)}")
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in ctx.db.execute("DESCRIBE " + native).fetchall()
    ]
    rows = ctx.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall()
    native_rows = ctx.db.execute(native).fetchall()
    assert [r[-1] for r in rows] == [r[-1] for r in native_rows] == [2, 1]
    lineage = Lineage(engine)
    for i, (name, expression) in enumerate(fields.items()):
        column = engine.column_lineage.describe(wt, "dev", "result", "result", name)
        assert column["complete"], column
        root = next(step for step in column["steps"] if step["id"] == column["root"])
        source_column = {"mixed": "k", "id": "id"}.get(name)
        assert [ref["column"] for ref in root["inputs"]] == ([source_column] if source_column else [])
        for row, values in enumerate(rows):
            result = lineage.explain(wt, "dev", output.id, row, name)
            assert result["complete"], result
            assert result["value"] == clean(values[i])
            assert [(c["row"], c["column"]) for c in result["contributions"]] == (
                [(1 - row, source_column)] if source_column else []
            )
            assert [(c["row"], c["column"]) for c in result["context"]] == [(1 - row, "id")]
            evaluated = result["calculation"]["evaluated"]
            if name == "mixed":
                first, second = output.volatile_values[i]
                draws = ctx.db.execute(
                    f"SELECT {qi(first)}, {qi(second)} FROM {qi(output.relation)} WHERE rowid=?", [row]
                ).fetchone()
                assert draws[0] != draws[1]
                assert evaluated == f"7 + {draws[0]} - {draws[1]}"
                assert ctx.db.execute("SELECT 7 + ?::DOUBLE - ?::DOUBLE", draws).fetchone()[0] == values[i]
            else:
                native_type = output.columns[i]["type"]
                assert ctx.db.execute(f"SELECT ({evaluated})::{native_type}").fetchone()[0] == values[i]
                if name in {"token", "other", "v4", "v7"}:
                    assert UUID(str(values[i])).version == UUID(str(native_rows[row][i])).version
                if expression in CLOCKS:
                    assert values[i] == rows[0][i]
    for row in range(3):
        impact = trace(engine, wt, "dev", source.id, row)
        assert impact["complete"], impact
        assert [r["row"] for r in impact["steps"][0].get("rows", [])] == ([1 - row] if row < 2 else [])
    assert [len([c for c in cols if c]) for cols in output.volatile_values] == [
        2 if n == "mixed" else 0 for n in fields
    ]


@pytest.mark.parametrize("source", ["", " FROM range(2)"])
def test_standalone_draw_is_its_own_origin(services, source):
    wt, engine, ctx, data = run_set(services, {}, "SELECT uuid() AS token" + source)
    output = data["result"]
    token = ctx.db.execute(f"SELECT token FROM {qi(output.relation)} WHERE rowid=0").fetchone()[0]
    for _ in range(2):
        result = Lineage(engine).explain(wt, "dev", output.id, 0, "token")
        assert result["complete"] and result["contributions"] == []
        assert result["value"] == str(token) and result["calculation"]["evaluated"] == f"'{token}'"
        assert result["calculation"]["formula"] == "UUID()"


@pytest.mark.parametrize(
    "query",
    [
        "SELECT id AS v FROM items WHERE random() >= 0",
        "SELECT CASE WHEN k=7 THEN uuid() END AS v FROM items ORDER BY id",
        "WITH q AS (SELECT id, now() AS v FROM items ORDER BY id) SELECT v FROM q",
    ],
)
def test_uncaptured_volatile_steps_are_incomplete(services, query):
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    native = query.replace("FROM items", f"FROM {qi(data['items'].table)}")
    rows = ctx.db.execute(f"SELECT * FROM {qi(data['result'].table)}").fetchall()
    oracle = ctx.db.execute(native).fetchall()
    assert [[v is None for v in r] for r in rows] == [[v is None for v in r] for r in oracle]
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "v")
    assert not result["complete"] and "original values" in result["warnings"][0]
    impact = trace(engine, wt, "dev", data["items"].id, 0)
    assert not impact["complete"] and "original values" in impact["steps"][0]["warning"]
    assert engine.column_lineage.describe(wt, "dev", "result", "result", "v")["complete"]


def test_missing_capture_never_replays_a_clock_or_draw(services):
    wt, engine, _, data = run_set(services, INPUTS, "SELECT k + random() AS v FROM items ORDER BY id")
    output = data["result"]
    output.witnesses = {}
    lineage = Lineage(engine)
    result = lineage.explain(wt, "dev", output.id, 0, "v")
    assert not result["complete"] and "captured input row" in result["warnings"][0]
    assert not trace(engine, wt, "dev", data["items"].id, 0)["complete"]
    output.volatile_values = []
    result = lineage.explain(wt, "dev", output.id, 0, "v")
    assert not result["complete"] and "original values" in result["warnings"][0]


def test_native_seed_and_transaction_clock():
    import duckdb

    from duckpad.materialize import plan_materialization

    query = "SELECT random() AS r, random() - random() AS v, now() + INTERVAL 1 SECOND AS later"
    with duckdb.connect() as db:
        db.execute("SET threads=1")
        db.execute("BEGIN")
        db.execute("SELECT setseed(0.25)")
        native = db.execute(query).fetchone()
        db.execute("SELECT setseed(0.25)")
        plan = plan_materialization(db, {"table": "sample", "bindings": {}, "sql": query}, {})
        db.execute(plan["sql"])
        assert db.execute("SELECT r, v, later FROM sample_storage").fetchone() == native
        first, second = plan["volatile_values"][1]
        (clock,) = plan["volatile_values"][2]
        assert (
            db.execute(
                f"SELECT r, {qi(first)}-{qi(second)}, {qi(clock)} + INTERVAL 1 SECOND FROM sample_storage"
            ).fetchone()
            == native
        )


@pytest.mark.parametrize(
    "expression",
    [
        "now() + INTERVAL 1 SECOND",
        "date_trunc('month', now())",
        "extract(year from CURRENT_DATE)",
        "strftime(now(), '%Y-%m-%d')",
        "epoch(current_timestamp)",
    ],
)
def test_compound_clock_equation_keeps_native_type(services, expression):
    wt, engine, ctx, data = run_set(services, {}, f"SELECT {expression} AS later")
    result = Lineage(engine).explain(wt, "dev", data["result"].id, 0, "later")
    assert result["complete"], result
    assert (
        clean(ctx.db.execute("SELECT " + result["calculation"]["evaluated"]).fetchone()[0]) == result["value"]
    )


def test_unaliased_clock_and_uuid_use_the_native_column_names(services):
    wt, engine, ctx, data = run_set(services, {}, "SELECT now(), uuid(), CURRENT_TIME")
    output = data["result"]
    native = ctx.db.execute("DESCRIBE SELECT now(), uuid(), CURRENT_TIME").fetchall()
    for col, expected in zip(output.columns, native, strict=True):
        assert (col["name"], col["type"]) == expected[:2]
        result = engine.column_lineage.describe(wt, "dev", "result", "result", col["name"])
        assert result["complete"] and result["steps"][0]["kind"] == "computed"


@pytest.mark.parametrize("factor", ["NULL::INT", "NULLIF(1,1)", "TRY_CAST('bad' AS INT)"])
def test_folded_null_does_not_consume_a_draw(factor):
    import duckdb

    from duckpad.materialize import plan_materialization

    query = f"SELECT {factor} * random() AS v, random() AS r"
    with duckdb.connect() as db:
        plan = plan_materialization(db, {"table": "sample", "bindings": {}, "sql": query}, {})
        assert plan["query"] == query and not plan.get("volatile_values")


def test_aligned_projection_uses_the_output_rowid_as_witness(services):
    query = "SELECT s.k + random() AS v, uuid() AS token, s.id FROM items AS s"
    wt, engine, ctx, data = run_set(services, INPUTS, query)
    source, output = data["items"], data["result"]
    assert output.witnesses == {"s": {"column": "rowid", "dataset": source.id}}
    (draw,) = output.volatile_values[0]
    stored = [r[0] for r in ctx.db.execute(f"DESCRIBE {qi(output.relation)}").fetchall()]
    assert stored == ["v", "token", "id", draw]
    rows = ctx.db.execute(f"SELECT v, {qi(draw)}, id FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    keys = dict(ctx.db.execute(f"SELECT id, k FROM {qi(source.table)}").fetchall())
    # Output row i holds input row i, whose key and draw give the published value.
    assert [(i, v) for v, _, i in rows] == [(i, keys[i] + d) for _, d, i in rows]
    assert [i for _, _, i in rows] == [1, 2, 3]
    lineage = Lineage(engine)
    for row, (_, value, identifier) in enumerate(rows):
        result = lineage.explain(wt, "dev", output.id, row, "v")
        assert result["complete"], result
        assert [(c["row"], c["column"]) for c in result["contributions"]] == [(row, "k")]
        assert result["calculation"]["evaluated"] == f"{keys[identifier]} + {value}"
        impact = trace(engine, wt, "dev", source.id, row)
        assert impact["complete"], impact
        assert [r["row"] for r in impact["steps"][0]["rows"]] == [row]


def plan_over(db, query, relation="inp", rows=3):
    """The materialization plan of a query reading one input relation."""
    from duckpad.datasets import Dataset
    from duckpad.materialize import plan_materialization

    columns = [{"name": "id", "type": "BIGINT"}, {"name": "k", "type": "BIGINT"}]
    data = Dataset(relation, "source", "result", columns, rows, "run", "", {}, {}, "f", relation)
    return plan_materialization(db, {"table": "out", "bindings": {}, "sql": query}, {relation: data})


@pytest.mark.parametrize(
    ("setup", "relation", "rows"),
    [
        ("DELETE FROM inp WHERE id = 0", "inp", 2),
        ("SET preserve_insertion_order = false", "inp", 3),
        ("CREATE VIEW shown AS SELECT *, rowid AS rowid FROM inp", "shown", 3),
    ],
)
def test_unaligned_rows_keep_a_stored_witness(setup, relation, rows):
    import duckdb

    with duckdb.connect() as db:
        db.execute("CREATE TABLE inp AS SELECT i AS id, i % 2 AS k FROM range(3) t(i)")
        db.execute(setup)
        plan = plan_over(db, f"SELECT k + random() AS v FROM {relation}", relation, rows)
        (witness,) = plan["witnesses"].values()
        assert witness["column"].startswith("__dp_witness_")


@pytest.mark.parametrize("expansion", ["generate_subscripts([1, 2], 1)", "regexp_split_to_table('a,b', ',')"])
def test_expanding_macro_keeps_one_native_draw_per_row(expansion):
    import duckdb

    query = f"SELECT {expansion} AS i, k + random() AS v FROM inp"
    with duckdb.connect() as db:
        db.execute("CREATE TABLE inp AS SELECT i AS id, i % 2 AS k FROM range(3) t(i)")
        plan = plan_over(db, query)
        assert plan["query"] == query and not plan.get("volatile_values")
        db.execute(plan["sql"])
        # As in native DuckDB, each expanded row draws its own value.
        assert db.execute("SELECT count(DISTINCT v) FROM out_storage").fetchone() == (6,)
