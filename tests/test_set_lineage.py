"""Executable coverage of binary and composed set operations in all three lineage dimensions."""

from collections import Counter

import pytest
from helpers import join_run

from duckpad.column_analysis import analyze
from duckpad.lineage import Lineage
from duckpad.row_impact import trace
from duckpad.util import qi

MODES = [
    "UNION",
    "UNION ALL",
    "UNION BY NAME",
    "UNION ALL BY NAME",
    "INTERSECT",
    "INTERSECT ALL",
    "EXCEPT",
    "EXCEPT ALL",
]


@pytest.mark.parametrize("mode", MODES)
def test_sql_set_operation_matrix(services, mode):
    store, projects, _, engine = services
    named = "BY NAME" in mode
    append = mode.startswith("UNION ALL")
    bag = mode in ("INTERSECT ALL", "EXCEPT ALL")
    left = "SELECT * FROM (VALUES ('01',NULL),('1',NULL),('1',NULL),('2',7),('5',9),('5',9)) t(\"RowID\",n)"
    right = (
        "SELECT "
        + ("n, id AS rowid, extra" if named else "id, n AS qty")
        + " FROM (VALUES (1,NULL,NULL::INT),(1,42,NULL),(2,7,NULL),(4,9,8),(5,9,NULL),(5,9,NULL)) t(id,n,extra)"
    )
    query = f"SELECT * FROM lhs {mode} SELECT * FROM rhs"
    bundle = {
        "flow": {
            "nodes": [{"id": n} for n in ("lhs", "rhs", "result")],
            "edges": [
                {"id": n, "source": n, "source_handle": "result", "target": "result", "target_handle": n}
                for n in ("lhs", "rhs")
            ],
        },
        "node_sql": {
            "nodes/lhs.sql": "-- @output result\n" + left,
            "nodes/rhs.sql": "-- @output result\n" + right,
            "nodes/result.sql": "-- @input lhs\n-- @input rhs\n-- @output result\n"
            + query.replace("FROM lhs", "FROM {{ lhs }}").replace("FROM rhs", "FROM {{ rhs }}"),
        },
    }
    worktree = projects.create("Set operations", bundle)["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success"
    context = engine.context(worktree, "dev")
    db = context.db
    data = {node: ports["result"] for node, ports in context.outputs.items()}
    output = data["result"]
    (statement,) = run["nodes"]["result"]["statements"]
    # Every mode stores its native result: ALL bags are paired when traced.
    assert statement["materialization_sql"][0] == f"CREATE TABLE {qi(output.relation)} AS {statement['sql']}"
    native = f"WITH lhs AS ({left}), rhs AS ({right}) {query}"
    columns = [c["name"] for c in output.columns]
    assert not output.witnesses
    assert not output.groups
    assert len(db.execute(f"DESCRIBE {qi(output.relation)}").fetchall()) == len(columns) + len(
        output.witnesses
    )
    assert [(c["name"], c["type"]) for c in output.columns] == [
        (row[0], row[1]) for row in db.execute("DESCRIBE " + native).fetchall()
    ]
    output_rows = db.execute(
        f"SELECT {', '.join(qi(output.stored(c)) for c in columns)} FROM {qi(output.relation)} ORDER BY rowid"
    ).fetchall()
    assert Counter(output_rows) == Counter(db.execute(native).fetchall())

    # Independent oracle: normalize each input explicitly to the native result types,
    # retaining physical row positions and the names of real (un-padded) cells.
    inputs = {
        "lhs": db.execute(f'SELECT "RowID",n{",NULL" if named else ""} FROM ({left})').fetchall(),
        "rhs": db.execute(
            f"SELECT {('rowid::VARCHAR,n,extra' if named else 'id::VARCHAR,qty')} FROM ({right})"
        ).fetchall(),
    }
    names = {
        "lhs": ["RowID", "n", *([None] if named else [])],
        "rhs": ["rowid", "n", "extra"] if named else ["id", "qty"],
    }
    schema = {n: {c["name"]: c["type"] for c in data[n].columns} for n in inputs}
    static = analyze(query, schema)
    assert [c["name"].lower() for c in static] == [n.lower() for n in columns]
    for index, definition in enumerate(static):
        assert definition["refs"] == [
            (n, fields[index])
            for n, fields in names.items()
            if fields[index] and (mode.startswith("UNION") or n == "lhs")
        ]
        assert {ref for clause in definition["selection"] for ref in clause["refs"]} == (
            set() if append else {(n, c) for n, cols in schema.items() for c in cols}
        )

    lineage = Lineage(engine)
    matched_rows = {}
    for row, values in enumerate(output_rows):
        matches = [
            (n, i)
            for n, records in inputs.items()
            for i, record in enumerate(records)
            if record == values
            and not (n == "rhs" and mode.startswith("EXCEPT"))
            and (not append or row == i + (len(inputs["lhs"]) if n == "rhs" else 0))
        ]
        if bag:
            # The k-th output occurrence of a tuple is its k-th left occurrence and, for
            # INTERSECT ALL, its k-th right one. EXCEPT ALL keeps the last left occurrences.
            # Each side supplies an occurrence only once.
            k = output_rows[: row + 1].count(values)
            paired = []
            for node in ("lhs", "rhs") if mode == "INTERSECT ALL" else ("lhs",):
                equal = [i for i, record in enumerate(inputs[node]) if record == values]
                cancelled = len(equal) - output_rows.count(values) if mode == "EXCEPT ALL" else 0
                identity = equal[cancelled + k - 1]
                assert (node, identity) in matches
                assert (node, identity) not in matched_rows
                matched_rows[node, identity] = row
                paired.append((node, identity))
            matches = paired
        for index, column in enumerate(columns):
            origin = lineage.explain(worktree, "dev", output.id, row, column, page_size=100)
            assert origin["complete"], origin
            expected = {(n, i, names[n][index]) for n, i in matches if names[n][index] is not None}
            assert origin["value"] == values[index] and origin["total"] == len(expected)
            assert {(c["node"], c["row"], c["column"]) for c in origin["contributions"]} == expected
            if not append:
                assert origin["calculation"]["selection"] == [mode]
                selection = {
                    (n, i, field)
                    for n, i in matches
                    for j, field in enumerate(names[n])
                    if field is not None and j != index
                }
                if mode.startswith("EXCEPT"):
                    selection.update(
                        ("rhs", i, field) for i in range(len(inputs["rhs"])) for field in names["rhs"]
                    )
                assert {(c["node"], c["row"], c["column"]) for c in origin["context"]} == selection
    for node, records in inputs.items():
        for row, values in enumerate(records):
            impact = trace(engine, worktree, "dev", data[node].id, row)
            (step,) = impact["steps"]
            expected = [i for i, record in enumerate(output_rows) if record == values]
            if append:
                expected = [row + (len(inputs["lhs"]) if node == "rhs" else 0)]
            if node == "rhs" and mode.startswith("EXCEPT"):
                expected = []
            if bag:
                expected = [matched_rows[node, row]] if (node, row) in matched_rows else []
            assert impact["complete"], impact
            assert step["state"] == ("kept" if expected else "discarded")
            assert [r["row"] for r in step.get("rows", [])] == expected


def test_static_by_name_keeps_distinct_duckdb_identifiers_before_execution(services):
    _, projects, _, engine = services
    worktree = projects.create(
        "Named columns",
        {
            "flow": {
                "nodes": [{"id": node} for node in ("lhs", "rhs", "combined")],
                "edges": [
                    {
                        "id": n,
                        "source": n,
                        "source_handle": "result",
                        "target": "combined",
                        "target_handle": n,
                    }
                    for n in ("lhs", "rhs")
                ],
            },
            "node_sql": {
                "nodes/lhs.sql": '-- @output result\nSELECT 1 AS "xß"',
                "nodes/rhs.sql": '-- @output result\nSELECT 2 AS "xSS"',
                "nodes/combined.sql": "-- @input lhs\n-- @input rhs\n-- @output result\nSELECT * FROM {{ lhs }} UNION BY NAME SELECT * FROM {{ rhs }}",
            },
        },
    )["id"]
    for name, parent in (("xß", "lhs"), ("xSS", "rhs")):
        result = engine.column_lineage.describe(worktree, "dev", "combined", "result", name)
        assert result["complete"]
        root = next(s for s in result["steps"] if s["id"] == result["root"])
        assert [(ref["node"], ref["column"]) for ref in root["inputs"]] == [(parent, name)]


def run_set(services, inputs, query):
    store, projects, _, engine = services
    template = query
    for name in inputs:
        template = template.replace("FROM " + name + " ", "FROM {{ " + name + " }} ")
    bundle = {
        "flow": {
            "nodes": [{"id": name} for name in [*inputs, "result"]],
            "edges": [
                {
                    "id": name,
                    "source": name,
                    "source_handle": "result",
                    "target": "result",
                    "target_handle": name,
                }
                for name in inputs
            ],
        },
        "node_sql": {f"nodes/{name}.sql": "-- @output result\n" + text for name, text in inputs.items()}
        | {
            "nodes/result.sql": "".join("-- @input " + name + "\n" for name in inputs)
            + "-- @output result\n"
            + template
        },
    }
    worktree = projects.create("Composed set", bundle)["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success", run["nodes"]
    context = engine.context(worktree, "dev")
    return worktree, engine, context, {name: outputs["result"] for name, outputs in context.outputs.items()}


def source_cells(engine, worktree, context, dataset, row, column):
    if dataset.node != "result":
        return {(dataset.node, row, column)}
    origin = Lineage(engine).explain(worktree, "dev", dataset.id, row, column, page_size=100)
    assert origin["complete"] and origin["total"] == len(origin["contributions"]), origin
    return {
        ref
        for c in origin["contributions"]
        for ref in source_cells(
            engine, worktree, context, context.datasets[c["dataset"]], c["row"], c["column"]
        )
    }


@pytest.mark.parametrize("mode", MODES)
def test_composed_set_matrix(services, mode):
    inputs = {
        "lhs": "SELECT * FROM (VALUES (1,1),(1,0),(3,1),(5,1)) t(k,keep)",
        "rhs": "SELECT * FROM (VALUES (1,1),(3,1),(6,1)) t(k,keep)",
        "third": "SELECT * FROM (VALUES (1,1),(7,1)) t(k,keep)",
    }
    query = (
        "WITH eligible(v) AS (SELECT k+1 AS projected FROM lhs WHERE keep=1) "
        "SELECT v FROM (SELECT * FROM eligible "
        + mode
        + " SELECT k+1 AS v FROM rhs WHERE keep=1 "
        + mode
        + " SELECT k+1 AS v FROM third WHERE keep=1) combined ORDER BY v DESC"
    )
    worktree, engine, context, data = run_set(services, inputs, query)
    db, output = context.db, data["result"]
    native = query.replace("WITH ", "WITH " + ", ".join(f"{n} AS ({q})" for n, q in inputs.items()) + ", ", 1)
    values = db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    assert values == db.execute(native).fetchall()
    assert output.columns == [
        {"name": r[0], "type": r[1]} for r in db.execute("DESCRIBE " + native).fetchall()
    ]
    assert output.set_query
    # Captured stage identities fit in four bytes.
    witnessed = [d for d in context.datasets.values() if d.id.startswith("set_stage_") and d.witnesses]
    assert witnessed
    for stage in witnessed:
        types = {r[0]: r[1] for r in db.execute(f"DESCRIBE {qi(stage.relation)}").fetchall()}
        assert {types[w["column"]] for w in stage.witnesses.values()} == {"INTEGER"}
    static = analyze(query, {n: {"k": "INTEGER", "keep": "INTEGER"} for n in inputs})
    assert static[0]["refs"] == [(n, "k") for n in (inputs if mode.startswith("UNION") else ["lhs"])]
    assert {ref for cond in static[0]["selection"] for ref in cond["refs"]} >= {(n, "keep") for n in inputs}

    forward = {}
    counts = Counter()
    for row, (value,) in enumerate(values):
        origins = source_cells(engine, worktree, context, output, row, "v")
        allowed = {
            (name, idx, "k")
            for name in inputs
            for idx, (key, keep) in enumerate(db.execute(f"SELECT * FROM {qi(data[name].table)}").fetchall())
            if key + 1 == value and keep and (not mode.startswith("EXCEPT") or name == "lhs")
        }
        if mode.startswith("UNION ALL"):
            assert len(origins) == 1 and origins <= allowed
        else:
            assert origins == allowed
        counts.update(origins)
        for name, idx, _ in origins:
            forward.setdefault((name, idx), []).append(row)
    if mode.startswith("UNION ALL"):
        assert all(count == 1 for count in counts.values())
    for name in inputs:
        for row in range(data[name].count):
            impact = trace(engine, worktree, "dev", data[name].id, row)
            assert impact["complete"], impact
            (step,) = impact["steps"]
            assert [r["row"] for r in step.get("rows", [])] == forward.get((name, row), [])


@pytest.mark.parametrize("mode", ["INTERSECT ALL", "EXCEPT ALL"])
@pytest.mark.parametrize("collated", [False, True], ids=["cast", "collation"])
def test_pairing_after_duckdb_alignment(services, mode, collated):
    inputs = (
        {"lhs": "SELECT v COLLATE nocase AS v FROM (VALUES ('A'),('A')) t(v)", "rhs": "SELECT 'a' AS v"}
        if collated
        else {
            "lhs": "SELECT * FROM (VALUES (9007199254740992),(9007199254740993)) t(v)",
            "rhs": "SELECT 9007199254740992::DOUBLE AS v",
        }
    )
    query = f"SELECT * FROM lhs {mode} SELECT * FROM rhs "
    worktree, engine, context, data = run_set(services, inputs, query)
    out = data["result"]
    native = "WITH " + ", ".join(f"{n} AS ({q})" for n, q in inputs.items()) + " " + query
    assert (
        context.db.execute(f"SELECT * FROM {qi(out.table)}").fetchall()
        == context.db.execute(native).fetchall()
    )
    origin = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert origin["complete"], origin
    (left,) = [c for c in origin["contributions"] if c["node"] == "lhs"]
    # Both left occurrences align to the output value: INTERSECT ALL pairs the first,
    # and the right occurrence cancels the first under EXCEPT ALL.
    assert left["row"] == (0 if mode == "INTERSECT ALL" else 1)
    for idx in range(2):
        result = trace(engine, worktree, "dev", data["lhs"].id, idx)
        assert result["complete"]
        assert result["steps"][0]["state"] == ("kept" if idx == left["row"] else "discarded")
    result = trace(engine, worktree, "dev", data["rhs"].id, 0)
    assert result["complete"] and result["steps"][0].get("row") == (0 if mode == "INTERSECT ALL" else None)
    if collated:
        assert all(c["value"] == "A" for c in origin["contributions"])
        assert any(c["value"] == "a" for c in origin["context"])


def test_named_append_binds_all_branches_and_retires_stages(services):
    inputs = {"lhs": "SELECT TRUE AS k", "rhs": "SELECT 1 AS k", "third": "SELECT 'tail' AS k, 3 AS extra"}
    query = (
        "SELECT k FROM lhs WHERE k UNION ALL BY NAME SELECT * FROM rhs "
        "UNION ALL BY NAME SELECT extra,k FROM third ORDER BY k"
    )
    worktree, engine, context, data = run_set(services, inputs, query)
    output = data["result"]
    assert context.db.execute(f"SELECT * FROM {qi(output.table)}").fetchall() == [
        ("1", None),
        ("tail", 3),
        ("true", None),
    ]
    static = analyze(
        query,
        {"lhs": {"k": "BOOLEAN"}, "rhs": {"k": "INTEGER"}, "third": {"extra": "INTEGER", "k": "VARCHAR"}},
    )
    assert static[1]["refs"] == [("third", "extra")]
    for field, expected in (("k", ["lhs", "rhs", "third"]), ("extra", ["third"])):
        description = engine.column_lineage.describe(worktree, "dev", "result", "result", field)
        assert description["complete"], description
        root = next(step for step in description["steps"] if step["id"] == description["root"])
        assert [(ref["node"], ref["column"]) for ref in root["inputs"]] == [
            (node, field) for node in expected
        ]
    for row, source in enumerate(["rhs", "third", "lhs"]):
        impact = trace(engine, worktree, "dev", data[source].id, 0)
        assert impact["complete"] and impact["steps"][0]["row"] == row
        origin = Lineage(engine).explain(worktree, "dev", output.id, row, "extra")
        assert origin["complete"] and origin["total"] == int(source == "third")
    old = {identity for identity in context.datasets if identity.startswith("set_stage_")}
    assert old
    run = join_run(engine.store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success"
    assert not old.intersection(context.datasets)
    assert not {r[0] for r in context.db.execute("SHOW TABLES").fetchall()}.intersection(
        old | {n + "_storage" for n in old}
    )


def test_sorted_limited_append_reads_public_rowid_and_reports_discards(services):
    inputs = {
        "lhs": 'SELECT * FROM (VALUES (80::BIGINT),(60::BIGINT)) t("RowID")',
        "rhs": 'SELECT 70::BIGINT AS "RowID"',
    }
    query = (
        'SELECT rowid AS v FROM lhs WHERE rowid>0 UNION ALL SELECT "RowID" AS v FROM rhs ORDER BY v LIMIT 1'
    )
    worktree, engine, context, data = run_set(services, inputs, query)
    out = data["result"]
    assert context.db.execute(f"SELECT * FROM {qi(out.table)}").fetchall() == [(60,)]
    origin = Lineage(engine).explain(worktree, "dev", out.id, 0, "v")
    assert origin["complete"] and origin["total"] == 1
    (selected,) = origin["contributions"]
    leaf = Lineage(engine).explain(worktree, "dev", selected["dataset"], selected["row"], selected["column"])
    assert [(c["node"], c["row"], c["value"]) for c in leaf["contributions"]] == [("lhs", 1, 60)]
    for name, idx, state in [("lhs", 0, "discarded"), ("lhs", 1, "kept"), ("rhs", 0, "discarded")]:
        impact = trace(engine, worktree, "dev", data[name].id, idx)
        assert impact["complete"] and impact["steps"][0]["state"] == state


def test_mixed_bags_with_an_input_on_both_sides(services):
    inputs = {
        "lhs": "SELECT * FROM (VALUES (1),(1),(2)) t(v)",
        "rhs": "SELECT * FROM (VALUES (1),(3)) t(v)",
        "third": "SELECT * FROM (VALUES (1),(2)) t(v)",
    }
    query = (
        "WITH candidates AS (SELECT * FROM lhs UNION ALL SELECT * FROM rhs ), "
        "excluded AS (SELECT * FROM rhs INTERSECT ALL SELECT * FROM third ) "
        "SELECT * FROM candidates EXCEPT ALL SELECT * FROM excluded ORDER BY v"
    )
    worktree, engine, context, data = run_set(services, inputs, query)
    output = data["result"]
    native = query.replace("WITH ", "WITH " + ", ".join(f"{n} AS ({q})" for n, q in inputs.items()) + ", ", 1)
    values = context.db.execute(f"SELECT v FROM {qi(output.relation)} ORDER BY rowid").fetchall()
    assert values == context.db.execute(native).fetchall() == [(1,), (1,), (2,), (3,)]
    survived = {}
    for row, (value,) in enumerate(values):
        ((source, idx, field),) = source_cells(engine, worktree, context, output, row, "v")
        assert source in ("lhs", "rhs") and field == "v"
        assert context.db.execute(
            f"SELECT v FROM {qi(data[source].relation)} WHERE rowid=?", [idx]
        ).fetchone() == (value,)
        assert (source, idx) not in survived
        survived[source, idx] = row
    for name in inputs:
        for idx in range(data[name].count):
            impact = trace(engine, worktree, "dev", data[name].id, idx)
            assert impact["complete"]
            assert impact["steps"][0].get("row") == survived.get((name, idx))


def test_composed_append_keeps_the_grouping_step(services):
    inputs = {"lhs": "SELECT * FROM (VALUES (1),(1),(2)) t(k)", "rhs": "SELECT 1 AS k"}
    query = "SELECT k, count(*) AS n FROM (SELECT k FROM lhs UNION ALL SELECT k FROM rhs ) u GROUP BY k ORDER BY k"
    worktree, engine, _, data = run_set(services, inputs, query)
    assert data["result"].set_query
    origin = Lineage(engine).explain(worktree, "dev", data["result"].id, 0, "n")
    assert origin["complete"] and origin["total"] == 3, origin
    for name in inputs:
        impact = trace(engine, worktree, "dev", data[name].id, 0)
        assert impact["complete"] and impact["steps"][0]["row"] == 0
