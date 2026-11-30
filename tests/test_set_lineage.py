"""Three-dimensional SQL coverage matrix for two materialized set operands."""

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
                {"id": n, "source": n, "sourceHandle": "result", "target": "result", "targetHandle": n}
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
    assert statement["materialization_sql"][0] == f"CREATE TABLE {qi(output.relation)} AS {statement['sql']}"
    native = f"WITH lhs AS ({left}), rhs AS ({right}) {query}"
    columns = [c["name"] for c in output.columns]
    assert not output.witnesses and not output.groups
    assert len(db.execute(f"DESCRIBE {qi(output.relation)}").fetchall()) == len(columns)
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
    for row, values in enumerate(output_rows):
        matches = [
            (n, i)
            for n, records in inputs.items()
            for i, record in enumerate(records)
            if record == values
            and not (n == "rhs" and mode.startswith("EXCEPT"))
            and (not append or row == i + (len(inputs["lhs"]) if n == "rhs" else 0))
        ]
        ambiguous = bag and any(inputs[n].count(values) > 1 for n, _ in matches)
        for index, column in enumerate(columns):
            origin = lineage.explain(worktree, "dev", output.id, row, column, page_size=100)
            assert origin["complete"] == (not ambiguous), origin
            if ambiguous:
                assert "duplicate input occurrences" in origin["warnings"][0]
                assert not origin["contributions"]
                continue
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
            if bag and expected and records.count(values) > 1:
                assert not impact["complete"] and step["state"] == "unknown"
                assert "duplicate input occurrences" in step["warning"]
            else:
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
                    {"id": n, "source": n, "sourceHandle": "result", "target": "combined", "targetHandle": n}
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
