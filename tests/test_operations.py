"""SQL operations, rather than node categories, determine access and execution."""

from pathlib import Path

import pytest

from duckpad.templates import compile_template, parse_template
from duckpad.util import Problem

FILES = {"file": Path("/resources"), "destination": Path("/exports")}


def compile_sql(sql, connections=None):
    template = parse_template(sql)
    return compile_template(
        template,
        {},
        {name: '"input_' + name + '"' for name in template["inputs"]},
        {name: "output_" + name for name in template["outputs"]},
        connections or {},
        FILES,
    )


def test_outputs_reading_external_or_no_flow_data_are_lineage_sources():
    statements = compile_sql("""-- @input rows
-- @param file: file = "orders.csv"
-- @output enriched
SELECT * FROM {{ rows }} JOIN read_csv({{ file }}) USING (id);
-- @output total
SELECT count(*) FROM {{ enriched }};
-- @output constant
SELECT * FROM (VALUES (1), (2)) t(id);
""")
    assert [s["source"] for s in statements] == [True, False, True]


def test_writing_nodes_need_write_connections_and_other_nodes_read_ones():
    connections = {"db": {"alias": "db_alias", "definition": {"capabilities": ["read"]}}}
    read = '-- @param c: connection = "db"\n-- @input rows\n-- @output result\nSELECT * FROM {{ c }}.orders;'
    write = (
        '-- @param c: connection = "db"\n-- @input rows\nINSERT INTO {{ c }}.orders SELECT * FROM {{ rows }};'
    )
    assert parse_template(write)["writes_external"]
    compile_sql(read, connections)
    with pytest.raises(Problem, match="Connection db does not support write"):
        compile_sql(write, connections)
    connections["db"]["definition"]["capabilities"] = ["write"]
    compile_sql(write, connections)
    with pytest.raises(Problem, match="Connection db does not support read"):
        compile_sql(read, connections)


@pytest.mark.parametrize(
    "sql",
    [
        "-- @output result\nSELECT * FROM other_node_connection.orders;",
        "-- @input rows\n-- @output result\nSELECT * FROM other_node_connection.input_rows;",
        "-- @input rows\nINSERT INTO {{ rows }} SELECT 1;",
        "-- @input rows\nCOPY {{ rows }} FROM '/undeclared.csv';",
        "-- @output result\nCOPY (SELECT 1) TO '/undeclared.csv';",
        '-- @param path: destination = "out.csv"\nCOPY (SELECT 1) TO {{ path }};\n-- @output result\nSELECT 1;',
        "-- @test check\nDELETE FROM data;",
        "-- @message\nINSERT INTO data SELECT 1;",
        "SELECT 1;",
    ],
)
def test_operations_cannot_bypass_declarations_or_mutate_outputs(sql):
    with pytest.raises(Problem):
        compile_sql(
            sql,
            {"other": {"alias": "other_node_connection", "definition": {"capabilities": ["read", "write"]}}},
        )


@pytest.mark.parametrize(
    "query",
    [
        # A CTE declared in a subquery does not hide a table of the same name elsewhere.
        "SELECT o.* FROM {{ rows }} i, (SELECT * FROM (WITH data_other AS (SELECT 1) "
        "SELECT * FROM data_other)) s, data_other o",
        "SELECT * FROM (WITH data_other AS (SELECT 1) SELECT 1) s, data_other",
        # Without RECURSIVE, a CTE sees only the CTEs declared before it, as in DuckDB.
        "WITH a AS (SELECT * FROM data_other), data_other AS (SELECT 1) SELECT * FROM a",
        "WITH data_other AS (SELECT * FROM data_other) SELECT * FROM data_other",
        "WITH RECURSIVE a AS (SELECT * FROM data_other), data_other AS (SELECT 1) SELECT * FROM a",
        # With RECURSIVE, a CTE sees itself only in the recursive term of a UNION [ALL].
        "WITH RECURSIVE data_other AS (SELECT * FROM data_other) SELECT * FROM {{ rows }}, data_other",
        "WITH RECURSIVE t AS (SELECT * FROM t UNION ALL SELECT * FROM t) SELECT * FROM t",
        "WITH RECURSIVE t AS (SELECT 1 AS v UNION ALL BY NAME SELECT * FROM t) SELECT * FROM t",
        "WITH RECURSIVE t AS (SELECT 1 AS v EXCEPT SELECT * FROM t) SELECT * FROM t",
        # DuckDB ignores ASCII case only: a long s or a Kelvin sign names another table.
        'WITH "\u017fecret" AS (SELECT 1) SELECT * FROM secret',
        'WITH "\u212aey" AS (SELECT 1) SELECT * FROM key',
        # A catalog other than a declared connection's.
        "SELECT * FROM memory.other_node_connection.orders",
    ],
)
def test_names_resolve_in_their_scope(query):
    with pytest.raises(Problem, match="Undeclared data access"):
        compile_sql(
            "-- @input rows\n-- @output result\n" + query + ";",
            {"other": {"alias": "other_node_connection", "definition": {"capabilities": ["read"]}}},
        )


@pytest.mark.parametrize(
    "query",
    [
        "WITH a AS (SELECT * FROM {{ rows }}) SELECT * FROM a UNION ALL SELECT * FROM (SELECT * FROM A)",
        "WITH a AS (SELECT 1 AS v), b AS (SELECT * FROM a) SELECT * FROM b, (SELECT * FROM a) c",
        "WITH RECURSIVE n AS (SELECT 1 AS v UNION ALL SELECT v + 1 FROM n WHERE v < 3) SELECT * FROM n",
        "WITH RECURSIVE n AS ((SELECT 1 AS v) UNION (SELECT v + 1 FROM (FROM N) s WHERE v < 3)) FROM n",
        "WITH RECURSIVE n AS ((SELECT 1 AS v UNION ALL SELECT v + 1 FROM n WHERE v < 3)) FROM n",
        "SELECT * FROM (WITH x AS (SELECT * FROM {{ rows }}) SELECT * FROM x WHERE EXISTS (FROM x))",
    ],
)
def test_ctes_remain_local_where_they_are_visible(query):
    compile_sql("-- @input rows\n-- @output result\n" + query + ";")


@pytest.mark.parametrize(
    "sql",
    [
        "-- @input rows\nCOPY {{ rows }} TO '/exports/other.csv' (FORMAT CSV);",
        "-- @input rows\nCOPY (WITH t AS (FROM {{ rows }}) FROM t) TO 's3://bucket/key.parquet';",
        '-- @input rows\n-- @param out: text = "/exports/out.csv"\nCOPY {{ rows }} TO {{ out }} (FORMAT CSV);',
        # A declared destination does not authorize another path.
        "-- @input rows\n-- @param path: destination = \"out.csv\"\nCOPY {{ rows }} TO '/exports/elsewhere.csv';",
        # The CONNECTION option must name the secret of the node's own connection.
        "-- @input rows\nCOPY {{ rows }} TO 'T' (FORMAT oraduck, CONNECTION 'other_secret');",
    ],
)
def test_copy_writes_only_to_declared_destinations(sql):
    with pytest.raises(Problem, match="COPY must write TO a declared destination"):
        compile_sql(sql)


ORACLE = {
    "oracle": {
        "alias": "oracle_alias",
        "secret_name": "oracle_secret",
        "definition": {"capabilities": ["read", "write"], "extensions": [{"name": "oraduck"}]},
    }
}
ORACLE_EXPORT = (
    '-- @input rows\n-- @param connection: connection = "oracle"\n-- @param secret: secret(connection) = ""\n'
)


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        # The CONNECTION option only loads a table in the connection's own format.
        (
            ORACLE_EXPORT + "COPY {{ rows }} TO 's3://other/x.xlsx' (FORMAT XLSX, CONNECTION {{ secret }});",
            "COPY must write TO a declared destination",
        ),
        (ORACLE_EXPORT + "COPY {{ rows }} TO 'x.csv' (CONNECTION {{ secret }});", "COPY must write TO"),
        # Partitioned files stay inside the destination.
        (
            '-- @input rows\n-- @param path: destination = "out"\n'
            "COPY {{ rows }} TO {{ path }} (FORMAT CSV, PER_THREAD_OUTPUT, FILENAME_PATTERN '../x_{i}');",
            "FILENAME_PATTERN must be a text",
        ),
        (
            '-- @input rows\n-- @param path: destination = "out"\n-- @param name: text = "../x_{i}"\n'
            "COPY {{ rows }} TO {{ path }} (FORMAT CSV, PER_THREAD_OUTPUT, FILENAME_PATTERN {{ name }});",
            "FILENAME_PATTERN must be a text",
        ),
        (
            '-- @input rows\n-- @param path: destination = "out"\n'
            "COPY {{ rows }} TO {{ path }} (FORMAT CSV, PER_THREAD_OUTPUT, FILE_EXTENSION 'x/../../y');",
            "FILE_EXTENSION must be a text",
        ),
    ],
)
def test_copy_options_never_widen_the_target(sql, message):
    with pytest.raises(Problem, match=message):
        compile_sql(sql, ORACLE)


def test_copy_accepts_declared_resources_and_connection_tables():
    connections = ORACLE
    (export,) = compile_sql(
        '-- @input rows\n-- @param path: destination = "out.csv"\n'
        "COPY {{ rows }} TO {{ path }} (FORMAT CSV, HEADER TRUE);"
    )
    assert export["export_file"] == {"path": "/exports/out.csv", "format": "csv"}
    compile_sql(
        '-- @input rows\n-- @param connection: connection = "oracle"\n'
        '-- @param secret: secret(connection) = ""\n-- @param table: text = "DEMO.TOTALS"\n'
        "COPY (SELECT * FROM {{ rows }}) TO {{ table }} (FORMAT oraduck, CONNECTION {{ secret }});",
        connections,
    )
    compile_sql(
        '-- @input rows\n-- @param path: destination = "out"\n'
        "COPY {{ rows }} TO {{ path }} (FORMAT CSV, PER_THREAD_OUTPUT, FILENAME_PATTERN 'part_{i}', "
        "FILE_EXTENSION 'txt');"
    )


def test_terminal_controls_are_not_external_writes():
    sql = "-- @test valid\nSELECT 1 WHERE false;\n-- @message\nSELECT 'info' AS level, 'OK' AS message;"
    assert not parse_template(sql)["writes_external"]
    assert len(compile_sql(sql)) == 2
