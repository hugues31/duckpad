"""Integers beyond ±(2^53 - 1) reach clients as their digits, wherever a row value is read.

JavaScript reads every JSON number as a double: `9007199254740993` would show as
`9007199254740992`. Rows, lineage, row impact and statistics send such integers as strings,
like DECIMAL values; integers within the bound stay numbers.
"""

import json

import pytest
from fastapi.testclient import TestClient
from helpers import join_run

from duckpad.app import create_app
from duckpad.bundle import bundle_to_files
from duckpad.execution.aggregates import Measure
from duckpad.execution.samples import Sample
from duckpad.row_impact import trace
from duckpad.services import Services

EXACT = 9007199254740993
# hash('x'): a UBIGINT surrogate key.
HASHED = 9649651756170474746
HUGE_MAX, HUGE_MIN = 2**127 - 1, -(2**127)
SOURCE = f"""-- @output result
SELECT id, account, huge::HUGEINT AS huge FROM (VALUES
    (1, {EXACT}::BIGINT, {HUGE_MAX}),
    (2, {EXACT}::BIGINT, 0),
    (3, -{EXACT}::BIGINT, {HUGE_MIN})
) AS accounts(id, account, huge);
"""
QUERY = """-- @input source
-- @output result
SELECT
    id,
    account,
    account + 1 AS next,
    hash('x') AS hashed,
    170141183460469231731687303715884105727::HUGEINT AS huge_max,
    (-170141183460469231731687303715884105727 - 1)::HUGEINT AS huge_min,
    340282366920938463463374607431768211455::UHUGEINT AS uhuge_max,
    9007199254740991::BIGINT AS safe_max,
    -9007199254740991::BIGINT AS safe_min,
    -9007199254740992::BIGINT AS beyond_min,
    [account, 1] AS listed
FROM {{ source }}
ORDER BY id;
"""
TOTALS = """-- @input source
-- @output result
SELECT sum(account) AS total, count(DISTINCT account) AS accounts FROM {{ source }} WHERE id < 3;
"""


def project(services, worktree=None):
    """A source of large accounts, a query reading them and an aggregate over them, all run.

    The project is created, or written into an existing worktree.
    """
    flow = {
        "name": "Large integers",
        "nodes": [
            {"id": "source", "params": {}},
            {"id": "query", "params": {}},
            {"id": "totals", "params": {}},
        ],
        "edges": [
            {
                "id": f"to-{node}",
                "source": "source",
                "source_handle": "result",
                "target": node,
                "target_handle": "source",
            }
            for node in ("query", "totals")
        ],
    }
    bundle = {
        "flow": flow,
        "templates": {},
        "node_sql": {"nodes/source.sql": SOURCE, "nodes/query.sql": QUERY, "nodes/totals.sql": TOTALS},
        "components": {},
        "documentation": {},
    }
    if worktree is None:
        worktree = services.projects.create("Large integers", bundle)["id"]
    else:
        revision = services.projects.snapshot(worktree)["revision"]
        services.projects.write(worktree, revision, bundle_to_files(bundle))
    run = join_run(services.store, services.engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success", run
    return worktree


@pytest.fixture(params=[False, True], ids=["embedded", "isolated"])
def services(tmp_path, request):
    # The isolated SQL worker sends its rows over JSON: they must reach the API with their types.
    instance = Services.open(tmp_path / "instance", isolated=request.param, enforce_access=request.param)
    yield instance
    instance.close()


def test_a_data_page_sends_integers_beyond_exact_doubles_as_their_digits(services):
    worktree = project(services)
    page = services.engine.preview(worktree, "dev", "query")
    names = [column["name"] for column in page["columns"]]
    first, _, last = (dict(zip(names, row["values"], strict=True)) for row in page["rows"])
    assert first == {
        "id": 1,
        "account": "9007199254740993",
        "next": "9007199254740994",
        "hashed": "9649651756170474746",
        "huge_max": "170141183460469231731687303715884105727",
        "huge_min": "-170141183460469231731687303715884105728",
        "uhuge_max": "340282366920938463463374607431768211455",
        "safe_max": 9007199254740991,
        "safe_min": -9007199254740991,
        "beyond_min": "-9007199254740992",
        "listed": ["9007199254740993", 1],
    }
    assert last["account"] == "-9007199254740993"
    # Searching and filtering read the stored values, not their JSON form.
    found = services.engine.preview(worktree, "dev", "query", sample=Sample(search="9007199254740993"))
    assert found["filtered_count"] == 3
    filtered = services.engine.preview(worktree, "dev", "query", sample=Sample(filter=f"account = {EXACT}"))
    assert [row["values"][0] for row in filtered["rows"]] == [1, 2]
    measures = [Measure(function="sum", column="account", alias="total")]
    total = services.engine.aggregate(worktree, "dev", "source", "result", [], measures, "", [], 10, 0)
    assert total["rows"] == [{"total": str(EXACT)}]


def test_statistics_of_large_integers_are_exact(services):
    worktree = project(services)
    columns = services.engine.compute_statistics(worktree, "dev", "source")["statistics"]["columns"]
    assert (columns["account"]["min"], columns["account"]["max"]) == (str(-EXACT), str(EXACT))
    assert (columns["huge"]["min"], columns["huge"]["max"]) == (str(HUGE_MIN), str(HUGE_MAX))


def test_lineage_explains_large_integers_with_their_digits(services):
    worktree = project(services)
    engine, lineage = services.engine, services.lineage
    page = engine.preview(worktree, "dev", "query")
    origin = lineage.explain(worktree, "dev", page["id"], 0, "account")
    assert origin["complete"], origin
    assert origin["value"] == "9007199254740993"
    (contribution,) = origin["contributions"]
    assert contribution["value"] == "9007199254740993"
    # The calculation is written with the integers the run read, beside the same digits.
    calculation = lineage.explain(worktree, "dev", page["id"], 0, "next")
    assert calculation["value"] == "9007199254740994"
    assert calculation["calculation"]["evaluated"] == "9007199254740993 + 1"
    rows = lineage.explain(
        worktree, "dev", page["id"], 0, "account", rows_dataset=contribution["dataset"], page_size=10
    )
    assert [row["values"] for row in rows["rows"]] == [[1, str(EXACT), str(HUGE_MAX)]]


def test_aggregates_groups_and_row_impact_keep_the_digits(services):
    worktree = project(services)
    engine, lineage = services.engine, services.lineage
    totals = engine.preview(worktree, "dev", "totals")
    assert totals["rows"][0]["values"] == ["18014398509481986", 1]
    total = lineage.explain(worktree, "dev", totals["id"], 0, "total")
    assert total["value"] == "18014398509481986"
    assert [item["value"] for item in total["contributions"]] == ["9007199254740993"] * 2
    distinct = lineage.explain(worktree, "dev", totals["id"], 0, "accounts")
    (group,) = distinct["groups"]
    assert (group["value"], group["key"]) == ("9007199254740993", "9007199254740993")
    chosen = lineage.explain(worktree, "dev", totals["id"], 0, "accounts", group=group["key"])
    assert chosen["group"] == "9007199254740993" and chosen["total"] == 2
    source = engine.context(worktree, "dev").outputs["source"]["result"]
    impact = trace(engine, worktree, "dev", source.id, 0)
    query = next(step for step in impact["steps"] if step["node"] == "query")
    assert query["rows"][0]["values"][1:3] == ["9007199254740993", "9007199254740994"]
    grouped = next(step for step in impact["steps"] if step["node"] == "totals")
    assert grouped["rows"][0]["values"] == ["18014398509481986", 1]


def test_agent_tools_and_the_api_send_the_digits(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, trusted_local=True)
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
            ).status_code
            == 200
        )
        tree = client.post("/api/projects", json={"name": "Large integers"}).json()
        worktree = project(app.state.services, tree["id"])
        agent = app.state.auth.create_user("agent", "agent-test-password")
        app.state.access.member(tree["project"], agent["id"], "reader")
        token = app.state.auth.create_api_token(agent, agent["id"], "Agent", scope="agent")

        def tool(name, **args):
            response = client.post(
                "/api/agent/tools/" + name,
                headers={"Authorization": "Bearer " + token["token"]},
                json={"worktree": worktree, **args},
            )
            assert response.status_code == 200 and response.json()["ok"], response.text
            return response.json()["result"]

        page = client.get(f"/api/worktrees/{worktree}/preview/query", params={"environment": "dev"})
        assert f'"{EXACT}"' in page.text and str(HASHED) in page.text
        assert page.json()["rows"][0]["values"][1] == str(EXACT)
        preview = tool("preview_output", node="query", columns=["account", "hashed", "safe_max"])
        assert preview["rows"][0]["values"] == [str(EXACT), str(HASHED), 9007199254740991]
        explained = tool("explain_value", dataset=preview["id"], row=0, column="account")
        assert explained["value"] == str(EXACT)
        assert explained["contributions"][0]["value"] == str(EXACT)
        aggregated = tool(
            "aggregate_output", node="totals", measures=[{"function": "max", "column": "total"}]
        )
        assert aggregated["rows"] == [{"max_total": "18014398509481986"}]
        assert json.loads(json.dumps(aggregated)) == aggregated
