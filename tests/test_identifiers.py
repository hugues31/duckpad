"""The identifier grammar of project files, enforced on save and on load with errors that state it."""

import copy

import pytest
from helpers import example_bundle

from duckpad.bundle import bundle_to_files, files_to_bundle
from duckpad.named_documents import KEY
from duckpad.project_files import matching
from duckpad.project_schema import problems
from duckpad.util import Problem


@pytest.fixture
def bundle(tmp_path):
    return example_bundle(tmp_path / "input.csv")


def messages(bundle):
    return [f"{error['file']}: {error['message']}" for error in problems(bundle)]


def test_a_valid_project_round_trips_through_its_files(bundle):
    bundle["flow"]["nodes"][2]["id"] = "_Total-2"
    bundle["flow"]["edges"][1]["target"] = "_Total-2"
    bundle["templates"]["clean.py"] = "import duckpad as dp\n"
    bundle["components"]["shared-1"] = {"nodes": [], "edges": []}
    files = bundle_to_files(bundle)
    assert {"templates/clean.py", "templates/total.sql", "components/shared-1.json"} <= files.keys()
    loaded = files_to_bundle(files)
    assert loaded["flow"] == bundle["flow"]
    assert loaded["templates"] == bundle["templates"]
    assert loaded["components"] == bundle["components"]


@pytest.mark.parametrize(
    "identity",
    ["orders.v2", "a::b", "-x", "x" * 101, "", "café", "a b"],
    ids=["dot", "instance-separator", "leading-hyphen", "too-long", "empty", "non-ascii", "space"],
)
def test_node_ids_follow_the_grammar(bundle, identity):
    bundle["flow"]["nodes"][2]["id"] = identity
    assert messages(bundle) == [
        f"flow.json: nodes.2.id: {identity!r} is not a valid ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -"
    ]
    with pytest.raises(Problem, match="is not a valid ID"):
        bundle_to_files(bundle)


def test_the_longest_id_is_valid(bundle):
    bundle["flow"]["nodes"][2]["id"] = "x" * 100
    bundle["flow"]["edges"][1]["target"] = "x" * 100
    assert problems(bundle) == []


def test_edge_ids_and_references_follow_the_grammar(bundle):
    bundle["flow"]["edges"][0]["id"] = "a.b"
    bundle["flow"]["edges"][1]["source"] = "filter::inner"
    assert messages(bundle) == [
        "flow.json: edges.0.id: 'a.b' is not a valid ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -",
        "flow.json: edges.1.source: 'filter::inner' is not a valid ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -",
    ]


def test_node_ids_are_unique_ignoring_case(bundle):
    bundle["flow"]["nodes"][2]["id"] = "Filter"
    assert messages(bundle) == ["flow.json: document: node IDs must be unique ignoring case: filter, Filter"]


def test_template_and_component_ids_follow_the_grammar(bundle):
    bundle["templates"]["orders.v2"] = "SELECT 1"
    bundle["components"]["a::b"] = {"nodes": []}
    assert messages(bundle) == [
        "templates/orders.v2.sql: file name: 'orders.v2' is not a valid template ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -; add .py for Python",
        "components/a::b.json: file name: 'a::b' is not a valid ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -",
    ]


def test_project_templates_cannot_take_the_prefix_kept_for_built_ins(bundle):
    bundle["templates"] |= {"Duckpad_orders": "SELECT 1", "duckpad_clean.py": "import duckpad as dp\n"}
    assert messages(bundle) == [
        "templates/Duckpad_orders.sql: file name: 'Duckpad_orders' is not a valid template ID: "
        "IDs starting with duckpad_ are kept for built-in templates",
        "templates/duckpad_clean.py: file name: 'duckpad_clean.py' is not a valid template ID: "
        "IDs starting with duckpad_ are kept for built-in templates",
    ]
    # A node may still name one, which a later built-in provides.
    del bundle["templates"]["Duckpad_orders"], bundle["templates"]["duckpad_clean.py"]
    bundle["flow"]["nodes"][1]["template"] = "duckpad_clean"
    assert not [message for message in messages(bundle) if "kept for built-in" in message]


def test_project_templates_cannot_differ_from_a_built_in_only_by_case(bundle):
    # Adding a Load CSV node would link templates/load_csv.sql beside it.
    bundle["templates"]["Load_CSV"] = "SELECT 1"
    assert messages(bundle) == [
        "templates/Load_CSV.sql: file name: 'Load_CSV' is not a valid template ID: "
        "it differs from the built-in template 'load_csv' only by case"
    ]


def test_node_template_and_component_references_follow_the_grammar(bundle):
    bundle["flow"]["nodes"][1]["template"] = "filter.sql"
    assert messages(bundle) == [
        "flow.json: nodes.1.template: 'filter.sql' is not a valid template ID: "
        "use 1 to 100 ASCII letters, digits, _ or -, not starting with -; add .py for Python"
    ]


def test_template_and_component_ids_are_unique_ignoring_case(bundle):
    bundle["templates"]["Total"] = bundle["templates"]["total"]
    # Another extension is another file.
    bundle["templates"]["total.py"] = "import duckpad as dp\n"
    bundle["components"] |= {"shared": {"nodes": []}, "SHARED": {"nodes": []}}
    assert messages(bundle) == [
        "templates/*: template IDs must be unique ignoring case: total, Total",
        "components/*.json: component IDs must be unique ignoring case: shared, SHARED",
    ]


def test_edge_handles_are_port_names(bundle):
    bundle["flow"]["edges"][0]["source_handle"] = "1result"
    bundle["flow"]["edges"][1]["target_handle"] = "source-2"
    assert messages(bundle) == [
        "flow.json: edges.0.source_handle: '1result' is not a valid port or parameter name: "
        "start with a letter or _, then letters, digits or _",
        "flow.json: edges.1.target_handle: 'source-2' is not a valid port or parameter name: "
        "start with a letter or _, then letters, digits or _",
    ]


def test_component_boundaries_name_ports_and_parameters(bundle):
    inner = copy.deepcopy(bundle["flow"])
    inner |= {
        "inputs": {"in put": {"node": "source", "port": "result"}},
        "outputs": {"rows": {"node": "total", "port": "re-sult"}},
        "parameters": {"min-amount": {"targets": [{"node": "filter", "param": "threshold"}]}},
    }
    bundle["components"]["report"] = inner
    assert messages(bundle) == [
        "components/report.json: parameters.min-amount.[key]: 'min-amount' is not a valid port or "
        "parameter name: start with a letter or _, then letters, digits or _",
        "components/report.json: inputs.in put.[key]: 'in put' is not a valid port or parameter name: "
        "start with a letter or _, then letters, digits or _",
        "components/report.json: outputs.rows.port: 're-sult' is not a valid port or parameter name: "
        "start with a letter or _, then letters, digits or _",
    ]


def test_file_patterns_and_output_keys_use_the_same_grammar():
    assert matching("nodes/orders-2.sql").section == "node_sql"
    assert matching("components/report/_inner.py").section == "node_sql"
    for path in ("nodes/orders.v2.sql", "nodes/-x.sql", f"nodes/{'x' * 101}.sql", "templates/a.py.sql"):
        assert matching(path) is None, path
    assert KEY.fullmatch("report::orders-2:result")
    for key in ("orders.v2:result", "orders:re-sult", "a:::b:result", "orders"):
        assert not KEY.fullmatch(key), key
