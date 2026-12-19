"""Stable error codes: the details clients act on and the interface translates."""

import ast
import json
from pathlib import Path

import duckdb
import pytest

from duckpad import project_extensions
from duckpad.python_contract import parse_python
from duckpad.util import Problem, error_detail, failure
from duckpad.validation import validate

ROOT = Path(__file__).parents[1]
CODES_FILE = ROOT / "frontend" / "src" / "errorCodes.json"
# A code beside its own message belongs to a project problem, a variable state or a protocol
# error, shown with that message; error details carry their code and parameters only.
MESSAGES = {"message", "error", "file"}


def constants(node):
    """The codes an expression can take: a literal, or either branch of a conditional."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return constants(node.body) | constants(node.orelse)
    return set()


def emitted():
    """Every literal code of an error detail in the server's code."""
    codes = set()
    for path in sorted((ROOT / "src" / "duckpad").rglob("*.py")):
        # The command-line client's own refusals never leave the client.
        if path.name == "client.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            keys = [key.value if isinstance(key, ast.Constant) else None for key in node.keys]
            if "code" in keys and not MESSAGES & set(keys):
                codes |= constants(node.values[keys.index("code")])
    return codes


@pytest.mark.skipif(not CODES_FILE.exists(), reason="The sdist has no frontend sources")
def test_every_code_the_server_emits_is_listed_for_the_interface():
    """A new code needs translations in every language (problems.test.ts), or a place among
    the codes whose English message stays because it carries a cause no translation restates."""
    listed = json.loads(CODES_FILE.read_text(encoding="utf-8"))
    translated, untranslated = set(listed["translated"]), set(listed["untranslated"])
    assert not translated & untranslated
    assert emitted() == translated | untranslated


def test_a_record_keeps_the_english_error_with_its_code():
    coded = Problem("Blocked by load", detail={"code": "upstream_failed", "nodes": ["load"]})
    assert failure(str(coded), error_detail(coded)) == {
        "error": "Blocked by load",
        "error_detail": {"code": "upstream_failed", "nodes": ["load"]},
    }
    # Details without a code, such as a list of problems, are not codes.
    for uncoded in (Problem("Invalid", 422, [{"file": "flow.json", "message": "Invalid"}]), ValueError("x")):
        assert error_detail(uncoded) is None
    assert failure("Conversion failed") == {"error": "Conversion failed", "error_detail": None}


def catalog_message(sql):
    with (
        duckdb.connect(config=project_extensions.EXPLICIT_LOADING) as db,
        pytest.raises(duckdb.Error) as raised,
    ):
        db.execute(sql)
    return str(raised.value)


def test_duckdb_catalog_errors_are_classified_once_on_the_server():
    """The interface links to the project's extensions from these codes, never from DuckDB's text."""
    for sql, name, kind in (
        ("SELECT st_point(1, 2)", "st_point", "Scalar"),
        ("SELECT * FROM st_read('a.shp')", "st_read", "Table"),
    ):
        message = catalog_message(sql)
        assert kind in message
        assert project_extensions.catalog_error(message) == {
            "code": "missing_extension",
            "extension": "spatial",
            "name": name,
        }
        # The explanation the node error shows keeps the code readable from it.
        assert project_extensions.catalog_error(project_extensions.explain_missing(message))["name"] == name
    assert project_extensions.catalog_error(catalog_message("SELECT lenght('a')")) == {
        "code": "unknown_function",
        "function": "lenght",
    }
    for other in (
        "Table orders does not exist",
        'Referenced column "function_id" not found',
        "Catalog Error: Table with name functions does not exist!",
        "Syntax error near SELECT",
    ):
        assert project_extensions.catalog_error(other) is None


def test_python_contract_problems_locate_their_line():
    code = 'import duckpad as dp\n\n\nclass Split(dp.Node, icon="fitler"):\n    pass\n'
    with pytest.raises(Problem) as raised:
        parse_python(code)
    assert raised.value.detail == {"code": "python_contract", "line": 4}
    with pytest.raises(Problem) as raised:
        parse_python("import duckpad as dp\nclass Split(dp.Node:\n")
    assert raised.value.detail == {"code": "python_contract", "line": 2}
    with pytest.raises(Problem) as raised:
        parse_python("x = 1\n")
    assert raised.value.detail == {"code": "python_contract"}


def test_saved_python_problems_carry_their_code_and_line():
    bundle = {
        "flow": {"nodes": [], "edges": []},
        "node_sql": {"nodes/broken.py": "import duckpad as dp\nclass Broken(dp.Node:\n"},
        "templates": {},
        "components": {},
        "documentation": {},
        "variables": {},
    }
    problem = next(p for p in validate(bundle) if p["file"] == "nodes/broken.py")
    assert problem["code"] == "python_contract" and problem["line"] == 2
    assert problem["message"].startswith("Python line 2: ")
