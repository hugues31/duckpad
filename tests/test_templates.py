import json
from pathlib import Path

import pytest

from duckpad.builtin_templates import BUILTINS
from duckpad.graph import connection_references
from duckpad.templates import compile_template, directives, executable_sql, parse_parameter, parse_template
from duckpad.util import Problem

EXPRESSIONS = parse_template(
    "-- @input source\n-- @param columns: expressions\n-- @output result\nSELECT {{ columns }} FROM {{ source }};"
)


@pytest.mark.parametrize(
    "sql",
    [
        "-- @param secret: secret\n-- @output result\nSELECT {{ secret }} AS x;",
        "-- @param name: text\n-- @param path: file(name)\n-- @output result\nSELECT {{ path }} AS x;",
        "-- @param path: destination(missing)\n-- @output result\nSELECT {{ path }} AS x;",
    ],
)
def test_resource_parameters_must_reference_a_connection_parameter(sql):
    with pytest.raises(Problem, match="declared connection parameter"):
        parse_template(sql)


@pytest.mark.parametrize("value", ["SUM(", "a, b FROM other_table", "a WHERE b > 1"])
def test_expression_lists_reject_invalid_sql_and_extra_clauses(value):
    with pytest.raises(Problem, match=r"(?i)expression list"):
        compile_template(
            EXPRESSIONS, {"columns": value}, {"source": '"input"'}, {"result": "out"}, {}, Path()
        )


def test_expression_lists_accept_projection_modifiers():
    statements = compile_template(
        EXPRESSIONS,
        {"columns": "l.*, SUM(amount) AS revenue"},
        {"source": '"input"'},
        {"result": "out"},
        {},
        Path(),
    )
    assert statements[0]["sql"] == 'SELECT l.*, SUM(amount) AS revenue FROM "input"'


@pytest.mark.parametrize(
    "directive",
    ["-- @label Renamed", "--@label Renamed", "  --   @label   Renamed  ", "--@description Renamed"],
)
def test_descriptive_directives_are_recognized_in_every_form(directive):
    sql = "-- @input source\n-- @output result\nSELECT * FROM {{ source }};"
    described = directive + "\n" + sql
    assert executable_sql(described) == sql
    assert directives(described)[0] == (directive.split("@")[1].split()[0], "Renamed")
    original, renamed = parse_template(sql)["blocks"][0], parse_template(described)["blocks"][0]
    assert original["sql"] == renamed["sql"]
    assert original["output"] == renamed["output"]
    assert renamed["source_lines"] == [line + 1 for line in original["source_lines"]]


@pytest.mark.parametrize(
    "styled",
    ["-- @icon Filter\n-- @color GREEN", "--@icon filter\n  --   @color   green  "],
)
def test_icon_and_color_style_a_template_without_changing_what_it_computes(styled):
    sql = "-- @label Paid\n-- @input source\n-- @output result\nSELECT * FROM {{ source }};"
    plain, template = parse_template(sql), parse_template(styled + "\n" + sql)
    # Names are case-insensitive; a template that declares none has neither key.
    assert (template["icon"], template["color"]) == ("filter", "green")
    assert "icon" not in plain and "color" not in plain
    assert executable_sql(styled + "\n" + sql) == executable_sql(sql)
    assert [block["sql"] for block in template["blocks"]] == [block["sql"] for block in plain["blocks"]]


def test_unknown_icon_and_color_names_never_invalidate_a_template():
    """The interface chooses what it can draw: a later version may know more names."""
    template = parse_template("-- @icon not-an-icon\n-- @color #ff0000\n-- @output result\nSELECT 1;")
    assert (template["icon"], template["color"]) == ("not-an-icon", "#ff0000")
    assert parse_template("-- @icon\n-- @output result\nSELECT 1;")["icon"] == ""


def test_directives_inside_sql_lines_are_not_directives():
    assert directives("SELECT 1 -- @input ghost\n-- @output result") == [("output", "result")]


def source(body):
    return parse_template(
        ""
        '-- @param connection: connection = "local"\n'
        '-- @param file: file(connection) = "a.csv"\n'
        '-- @param other: file(connection) = "b.csv"\n'
        '-- @param delimiter: text = ","\n'
        "-- @output result\n" + body
    )


LOCAL = {
    "local": {
        "alias": "local",
        "definition": {"family": "storage", "capabilities": ["read"]},
        "values": {"root": "/data"},
    }
}


@pytest.mark.parametrize(
    "body",
    [
        "SELECT * FROM read_csv({{ file }}, delim={{ delimiter }}, header=true, types={'id': 'INT'})",
        "SELECT * FROM read_csv([{{ file }}, {{ other }}])",
        "SELECT * FROM read_csv({{ file }}) AS a JOIN read_parquet({{ other }}) AS b USING (id)",
        "SELECT * FROM range(3)",
    ],
)
def test_source_readers_accept_declared_resources(body):
    compile_template(source(body), {}, {}, {"result": "out"}, LOCAL, Path())


@pytest.mark.parametrize(
    "body",
    [
        "SELECT * FROM read_csv([{{ file }}, '/elsewhere/other.csv'])",
        "SELECT * FROM read_csv({{ file }}, '/elsewhere/other.csv')",
        "SELECT * FROM read_csv('/elsewhere/other.csv', delim={{ file }})",
        "SELECT * FROM read_csv({{ file }} || '.bak')",
        "SELECT * FROM read_csv(files := '/elsewhere/other.csv')",
        "SELECT * FROM read_csv({{ file }}, types=(SELECT * FROM read_text('/elsewhere/secret')))",
        "SELECT * FROM read_csv({{ file }}) AS a JOIN read_csv('/elsewhere/other.csv') AS b USING (id)",
    ],
)
def test_source_readers_reject_undeclared_or_unverifiable_files(body):
    with pytest.raises(Problem, match="declared file resource parameters"):
        compile_template(source(body), {}, {}, {"result": "out"}, LOCAL, Path())


PROJECT_FILES = {"file": Path("/resources"), "destination": Path("/exports")}
FILE_TEMPLATES = [
    "load_csv",
    "load_parquet",
    "load_xlsx",
    "load_json",
    "load_delta",
    "export_csv",
    "export_xlsx",
]


@pytest.mark.parametrize("name", ["load_csv", "load_parquet", "load_xlsx", "load_json"])
def test_file_readers_start_empty_and_request_a_file(name):
    template = parse_template(BUILTINS[name])
    assert next(p for p in template["parameters"] if p["name"] == "file")["default"] == ""
    with pytest.raises(Problem, match="Choose or upload a file"):
        compile_template(template, {}, {}, {"result": "out"}, {}, PROJECT_FILES)


@pytest.mark.parametrize("name", FILE_TEMPLATES)
def test_builtin_file_templates_default_to_project_files(name):
    template = parse_template(BUILTINS[name])
    [connection] = [p for p in template["parameters"] if p["type"] == "connection"]
    assert connection["default"] == ""
    node = {"parsed": template, "params": {}}
    assert connection_references(node) == []
    assert connection_references({**node, "params": {"connection": "lake"}}) == ["lake"]


@pytest.mark.parametrize(
    ("name", "params", "path"),
    [
        ("load_csv", {"file": "orders.csv"}, "/resources/orders.csv"),
        ("load_parquet", {"file": "inbox/customers.parquet"}, "/resources/inbox/customers.parquet"),
        ("load_xlsx", {"file": "/resources/abc_budget.xlsx"}, "/resources/abc_budget.xlsx"),
        ("load_csv", {"connection": "local", "file": "orders.csv"}, "/data/orders.csv"),
        ("load_delta", {"connection": "local", "file": "lake/orders"}, "/data/lake/orders"),
        ("load_csv", {"file": "s3://bucket/orders.csv"}, "s3://bucket/orders.csv"),
        ("export_csv", {}, "/exports/export.csv"),
        ("export_xlsx", {"destination": "reports/budget.xlsx"}, "/exports/reports/budget.xlsx"),
    ],
)
def test_relative_project_file_sources_resolve_under_resources_and_destinations_under_exports(
    name, params, path
):
    connections = {
        "local": {
            "alias": "local",
            "definition": {"family": "storage", "capabilities": ["read", "write"]},
            "values": {"root": "/data"},
        }
    }
    inputs = {"source": '"input"'} if name.startswith("export") else {}
    [statement] = compile_template(
        parse_template(BUILTINS[name]), params, inputs, {"result": "out"}, connections, PROJECT_FILES
    )
    assert f"'{path}'" in statement["sql"]


@pytest.mark.parametrize(
    ("root", "file", "path"),
    [
        ("gs://bucket/landing/", "a.csv", "gs://bucket/landing/a.csv"),
        ("s3://bucket/landing", "inbox/a.csv", "s3://bucket/landing/inbox/a.csv"),
        ("s3://bucket/landing", "s3://other/b.csv", "s3://other/b.csv"),
        ("/srv/finance", "inbox/budget.xlsx", "/srv/finance/inbox/budget.xlsx"),
        ("", "/srv/elsewhere/a.csv", "/srv/elsewhere/a.csv"),
    ],
)
def test_storage_roots_receive_relative_paths_and_uri_roots_stay_as_written(root, file, path):
    connections = {
        "lake": {
            "alias": "lake",
            "definition": {"family": "storage", "capabilities": ["read"]},
            "values": {"root": root},
        }
    }
    [statement] = compile_template(
        parse_template(BUILTINS["load_csv"]),
        {"connection": "lake", "file": file},
        {},
        {"result": "out"},
        connections,
        PROJECT_FILES,
    )
    assert f"READ_CSV('{path}'" in statement["sql"]


@pytest.mark.parametrize(
    ("root", "file", "expected"),
    [
        ("s3://bucket/landing", "inbox/{{ var.name }}.csv", "s3://bucket/landing/inbox/orders.csv"),
        ("s3://bucket/landing", "s3://bucket/other/{{ var.name }}.csv", "outside the connection root"),
        ("", "{{ var.name }}.csv", "has no root in this environment"),
    ],
)
def test_path_references_stay_under_storage_roots(root, file, expected):
    connections = {
        "lake": {
            "alias": "lake",
            "definition": {"family": "storage", "capabilities": ["read"]},
            "values": {"root": root},
        }
    }

    def compile_path():
        [statement] = compile_template(
            parse_template(BUILTINS["load_csv"]),
            {"connection": "lake", "file": file},
            {},
            {"result": "out"},
            connections,
            PROJECT_FILES,
            variables={"name": {"type": "text", "value": "orders"}},
        )
        return statement["sql"]

    if expected.startswith("s3://"):
        assert f"READ_CSV('{expected}'" in compile_path()
    else:
        with pytest.raises(Problem, match=expected):
            compile_path()


def test_file_locations_need_a_storage_connection_with_a_root_for_relative_paths():
    def compile_with(definition, values, file="a.csv"):
        connection = {"alias": "conn", "definition": definition, "values": values}
        return compile_template(
            parse_template(BUILTINS["load_csv"]),
            {"connection": "conn", "file": file},
            {},
            {"result": "out"},
            {"conn": connection},
            PROJECT_FILES,
        )

    with pytest.raises(Problem, match="Connection conn is not a file storage location"):
        compile_with({"family": "database", "capabilities": ["read"]}, {"root": "/data"})
    # Relative paths never fall back to project files once a location is chosen.
    with pytest.raises(Problem, match="Connection conn has no root in this environment"):
        compile_with({"family": "storage", "capabilities": ["read"]}, {"root": ""})


def test_a_connection_without_a_value_selects_project_files():
    template = parse_template(
        "-- @param connection: connection\n-- @param file: file(connection)\n"
        "-- @output result\nSELECT * FROM read_csv({{ file }});"
    )
    [statement] = compile_template(template, {"file": "a.csv"}, {}, {"result": "out"}, {}, PROJECT_FILES)
    assert statement["sql"] == "SELECT * FROM READ_CSV('/resources/a.csv')"


def test_sql_using_an_empty_connection_asks_for_one():
    with pytest.raises(Problem, match="Choose a connection for connection"):
        compile_template(
            parse_template(BUILTINS["load_table"]),
            {"connection": "", "table": "orders"},
            {},
            {"result": "out"},
            {},
            PROJECT_FILES,
        )
    with pytest.raises(Problem, match="Choose a connection for connection"):
        compile_template(
            parse_template(BUILTINS["export_oracle"]),
            {"connection": ""},
            {"source": '"input"'},
            {},
            {},
            PROJECT_FILES,
        )


def export(body, parameters='-- @param target: destination(connection) = "out.csv"\n'):
    return parse_template('-- @input rows\n-- @param connection: connection = "local"\n' + parameters + body)


def test_downloadable_exports_are_recognized_by_their_sql():
    assert parse_template(BUILTINS["export_csv"])["download"] == {"parameter": "destination", "format": "csv"}
    assert parse_template(BUILTINS["export_xlsx"])["download"] == {
        "parameter": "destination",
        "format": "xlsx",
    }
    assert parse_template(BUILTINS["export_oracle"])["download"] is None
    assert parse_template(BUILTINS["load_csv"])["download"] is None
    assert export("COPY (SELECT id FROM {{ rows }}) TO {{ target }} (FORMAT CSV, HEADER true);")[
        "download"
    ] == {"parameter": "target", "format": "csv"}


@pytest.mark.parametrize(
    "body",
    [
        "COPY {{ rows }} TO {{ target }} (FORMAT JSON);",
        "COPY {{ rows }} TO {{ target }} (FORMAT {{ format }});",
        "COPY {{ rows }} TO {{ target }} (FORMAT CSV, COMPRESSION gzip);",
        "COPY {{ rows }} TO 'fixed.csv' (FORMAT CSV);",
        "INSERT INTO {{ connection }}.{{ format }} SELECT * FROM {{ rows }};",
        "COPY {{ rows }} TO {{ target }} (FORMAT CSV);\nCOPY {{ rows }} TO {{ target }} (FORMAT CSV);",
    ],
)
def test_exports_without_a_single_supported_local_file_are_not_downloadable(body):
    parameters = (
        '-- @param target: destination(connection) = "out.csv"\n-- @param format: keyword(csv|parquet)\n'
    )
    assert export(body, parameters)["download"] is None


def test_schema_and_table_names_are_chosen_from_their_connection():
    with pytest.raises(Problem, match="schema must reference a declared connection parameter"):
        parse_template("-- @param schema: schema_name\n-- @output result\nSELECT 1;")
    with pytest.raises(Problem, match="table must reference a declared schema_name parameter"):
        parse_template(
            "-- @param connection: connection\n-- @param table: table_name(connection)\n"
            "-- @output result\nSELECT 1;"
        )
    template = parse_template(BUILTINS["load_table"])
    connections = {"pg": {"alias": "conn_1", "definition": {"capabilities": ["read"]}, "values": {}}}
    # One quoted name each, even with dots or quotes.
    [statement] = compile_template(
        template,
        {"connection": "pg", "schema": 'Sales "EU"', "table": "orders.2026"},
        {},
        {"result": "out"},
        connections,
        PROJECT_FILES,
    )
    assert statement["sql"] == 'SELECT * FROM "conn_1"."Sales ""EU"""."orders.2026"'
    with pytest.raises(Problem, match="Choose a table for table"):
        compile_template(template, {"connection": "pg"}, {}, {"result": "out"}, connections, PROJECT_FILES)
    export = parse_template(BUILTINS["export_table"])
    assert export["download"] is None
    connections["pg"]["definition"]["capabilities"].append("write")
    [insert] = compile_template(
        export, {"connection": "pg", "table": "totals"}, {"source": '"input"'}, {}, connections, PROJECT_FILES
    )
    assert insert["sql"] == 'INSERT INTO "conn_1"."public"."totals" BY NAME SELECT * FROM "input"'


LINT_CASES_FILE = Path(__file__).parents[1] / "frontend" / "src" / "sqlTemplateLint.json"
LINT_CASES = json.loads(LINT_CASES_FILE.read_text()) if LINT_CASES_FILE.exists() else []


@pytest.mark.skipif(not LINT_CASES_FILE.exists(), reason="The sdist has no frontend sources")
@pytest.mark.parametrize("case", LINT_CASES, ids=[case["name"] for case in LINT_CASES])
def test_editor_lint_errors_are_parse_errors(case):
    """The code editor flags these templates as it parses them (sqlTemplate.test.ts)."""
    if case["errors"]:
        with pytest.raises(Problem):
            parse_template(case["sql"])
    else:
        parse_template(case["sql"])


DECLARATIONS_FILE = Path(__file__).parents[1] / "frontend" / "src" / "parameterDeclarations.json"
DECLARATIONS = json.loads(DECLARATIONS_FILE.read_text()) if DECLARATIONS_FILE.exists() else []


@pytest.mark.skipif(not DECLARATIONS_FILE.exists(), reason="The sdist has no frontend sources")
@pytest.mark.parametrize("case", DECLARATIONS, ids=[case["declaration"] for case in DECLARATIONS])
def test_parameter_declarations_follow_one_strict_grammar(case):
    """The code editor reads the same declarations the same way (sqlTemplate.test.ts)."""
    if "error" in case:
        with pytest.raises(Problem):
            parse_parameter(case["declaration"])
    else:
        assert parse_parameter(case["declaration"]) == case["parameter"]


TYPES_FILE = Path(__file__).parents[1] / "frontend" / "src" / "parameterTypes.json"


@pytest.mark.skipif(not TYPES_FILE.exists(), reason="The sdist has no frontend sources")
def test_the_code_editor_knows_every_parameter_type():
    """parameterType.ts reads the types, and what their argument names, from parameterTypes.json."""
    from duckpad import data_preparation, guided_parameters, templates

    known = json.loads(TYPES_FILE.read_text())

    def naming(*kinds):
        return {name for name, kind in known["types"].items() if kind in kinds}

    assert set(known["types"]) == templates.PARAMETER_TYPES
    assert naming("options") == templates.OPTION_TYPES
    assert naming("input", "inputs") == templates.INPUT_TYPES
    assert naming("inputs") == guided_parameters.PAIRED_TYPES
    assert naming("connection") == templates.CONNECTION_BOUND
    # table_name names a schema_name parameter, so database object names take arguments too.
    assert naming("options", "input", "inputs", "connection", "schema") == templates.ARGUMENT_TYPES
    assert set(templates.OBJECT_NAMES) <= naming("connection", "schema")
    assert set(known["optionalArgument"]) == templates.OPTIONAL_ARGUMENT
    assert (naming("item"), tuple(known["listItems"])) == ({"list"}, templates.LIST_ITEM_TYPES)
    assert set(known["guided"]) == guided_parameters.GUIDED_TYPES
    assert set(known["preparation"]) == data_preparation.PREPARATION_TYPES


@pytest.mark.parametrize(
    "reference",
    ["'{{ status }}'", '"{{ status }}"', "$${{ status }}$$", "'paid {{ status }} only'"],
)
def test_references_inside_quotes_are_refused(reference):
    with pytest.raises(Problem, match="outside quotes"):
        parse_template(
            "-- @input source\n-- @param status: text\n-- @output result\n"
            f"SELECT * FROM {{{{ source }}}} WHERE status = {reference};"
        )


def test_references_inside_comments_are_left_alone():
    parse_template(
        "-- @input source\n-- @param status: text\n-- @output result\n"
        "SELECT * FROM {{ source }} -- WHERE status = {{ status }}\n;"
    )


@pytest.mark.parametrize("parameter", ["amount: column(orders)", "rule: expression(orders)"])
def test_input_bound_types_must_name_a_declared_input(parameter):
    with pytest.raises(Problem, match="declared input ports"):
        parse_template(
            f"-- @input source\n-- @param {parameter}\n-- @output result\nSELECT * FROM {{{{ source }}}};"
        )


def test_declarations_are_read_in_canonical_form():
    template = parse_template(
        '-- @input source\n-- @param mode: keyword( inner | left ) = "left"\n'
        '-- @param status: choice(paid | refunded) = "paid" label="Status"\n-- @output result\n'
        "SELECT * FROM {{ source }} {{ mode }} JOIN {{ source }} AS b ON TRUE WHERE status = {{ status }};"
    )
    mode, status = template["parameters"]
    assert (mode["type"], status["type"], status["label"]) == (
        "keyword(inner|left)",
        "choice(paid|refunded)",
        "Status",
    )
    [statement] = compile_template(template, {}, {"source": '"orders"'}, {"result": "out"}, {}, PROJECT_FILES)
    assert " LEFT JOIN " in statement["sql"] and statement["bindings"] == {"status": "paid"}


@pytest.mark.parametrize(
    ("declaration", "value"),
    [
        ("expression", "status = 'paid' OR status = 'refunded'"),
        ("conditions(source)", "status = 'paid' OR status = 'refunded'"),
        (
            "conditions(source)",
            {
                "mode": "or",
                "conditions": [
                    {"column": "status", "operator": "=", "value": "paid"},
                    {"column": "status", "operator": "=", "value": "refunded"},
                ],
            },
        ),
    ],
    ids=["expression", "advanced SQL", "form"],
)
def test_inserted_predicates_keep_their_meaning_next_to_other_conditions(declaration, value):
    """Advanced SQL, a form value and an expression parameter compile alike, inside parentheses."""
    template = parse_template(
        f"-- @input source\n-- @param rule: {declaration}\n-- @output result\n"
        "SELECT * FROM {{ source }} WHERE {{ rule }} AND amount > 0;"
    )
    [statement] = compile_template(
        template, {"rule": value}, {"source": '"orders"'}, {"result": "out"}, {}, {}
    )
    sql = statement["sql"].replace('"status"', "status")
    assert sql.endswith("WHERE (status = 'paid' OR status = 'refunded') AND amount > 0")


@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        ("(1, 2)", "id IN (1, 2)"),
        ("amount AS total", "SELECT amount AS total FROM"),
        ("COALESCE(a, b)", "SELECT COALESCE(a, b) FROM"),
        ("NOT paid", "SELECT (NOT paid) FROM"),
        ("amount BETWEEN 1 AND 2", "(amount BETWEEN 1 AND 2)"),
    ],
    ids=["tuple", "alias", "function", "not", "between"],
)
def test_only_operators_are_inserted_in_parentheses(value, rendered):
    """A tuple, a function or an aliased column keep their place, as they did before parentheses."""
    sql = (
        "SELECT * FROM {{ source }} WHERE id IN {{ e }}"
        if value.startswith("(")
        else "SELECT {{ e }} FROM {{ source }}"
    )
    template = parse_template(f"-- @input source\n-- @param e: expression\n-- @output result\n{sql};")
    [statement] = compile_template(template, {"e": value}, {"source": '"orders"'}, {"result": "out"}, {}, {})
    assert rendered in statement["sql"]


@pytest.mark.parametrize("declaration", ["identifier", "column", "column(source)", "list<column>"])
def test_names_with_dots_are_one_quoted_identifier_for_every_type(declaration):
    template = parse_template(
        f"-- @input source\n-- @param name: {declaration}\n-- @output result\n"
        "SELECT *, 1 AS {{ name }} FROM {{ source }};"
    )
    value = ["rank.v2"] if declaration.startswith("list") else "rank.v2"
    [statement] = compile_template(
        template, {"name": value}, {"source": '"orders"'}, {"result": "out"}, {}, {}
    )
    assert 'AS "rank.v2" FROM' in statement["sql"]


def test_python_parameters_carry_the_parts_of_their_type():
    template = parse_template(
        "import typing\n\nimport duckpad as dp\n\n\nclass Pick(dp.Node):\n"
        "    mode: typing.Literal['a', 'b'] = 'a'\n\n    def run(self) -> None:\n        return None\n",
        "python",
    )
    [mode] = template["parameters"]
    assert (mode["type"], mode["base"], mode["options"]) == ("choice(a|b)", "choice", ["a", "b"])


@pytest.mark.parametrize("choices", ["'paid ', 'refunded'", "'', 'a'", "'a', 'a'", "'a(b', 'c'"])
def test_python_choices_are_values_a_form_can_send(choices):
    code = (
        "import typing\n\nimport duckpad as dp\n\n\nclass Pick(dp.Node):\n"
        f"    mode: typing.Literal[{choices}]\n\n    def run(self) -> None:\n        return None\n"
    )
    with pytest.raises(Problem, match="Choices must be a nonempty list of distinct"):
        parse_template(code, "python")


def test_sql_parameter_names_are_unique_ignoring_case():
    """DuckDB binds `$a` and `$A` as one parameter."""
    with pytest.raises(Problem, match="unique names, ignoring case"):
        parse_template("-- @param a: text\n-- @param A: text\n-- @output result\nSELECT {{ a }}, {{ A }};")


@pytest.mark.parametrize("default", ["1e400", '{"$var": -1e400}'])
def test_defaults_beyond_the_double_range_are_refused(default):
    with pytest.raises(Problem, match="write values as JSON"):
        parse_parameter(f"rule: conditions(source) = {default}")


def test_guided_forms_without_a_stored_value_run_what_they_show():
    template = parse_template(
        "-- @input source\n-- @param rule: conditions(source)\n-- @param keys: columns(source)\n"
        "-- @output result\nSELECT * FROM {{ source }} WHERE {{ rule }};\n"
        "-- @output keyed\nSELECT {{ keys }} FROM {{ source }};"
    )
    with pytest.raises(Problem, match="Choose at least one column"):
        compile_template(template, {}, {"source": '"orders"'}, {"result": "a", "keyed": "b"}, {}, {})
    statements = compile_template(
        template, {"keys": ["id"]}, {"source": '"orders"'}, {"result": "a", "keyed": "b"}, {}, {}
    )
    assert statements[0]["sql"].endswith("WHERE TRUE")
