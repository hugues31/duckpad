"""The catalog tools of agents: what they find, the SQL they run, and what they never reveal."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import duckdb
import httpx2
import pytest
from fastapi.testclient import TestClient
from helpers import join_run
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from test_mcp import served
from test_published_datasets import Instance, flow

from duckpad import agent_tools, catalog_sql, mcp_server
from duckpad.app import create_app
from duckpad.assistant.tools import LOST_ACCESS, Dependencies
from duckpad.auth import CATALOG_ONLY
from duckpad.util import Problem

ORDERS = """-- @label Orders
-- @output result
SELECT i AS order_id,
       CASE WHEN i % 3 = 0 THEN 'c2' ELSE 'c1' END AS customer_id,
       'buyer' || i || '@example.test' AS email,
       (i * 10)::DECIMAL(12, 2) AS amount,
       CASE WHEN i % 2 = 0 THEN 'Île-de-France' ELSE 'Bretagne' END AS region,
       DATE '2026-01-01' + i::INT AS ordered
FROM range(1, 7) t(i);
-- @test order_id_unique
SELECT order_id FROM {{ result }} GROUP BY order_id HAVING COUNT(*) > 1;
"""
CUSTOMERS = """-- @label Customers
-- @output result
SELECT * FROM (VALUES ('c1', 'Retail'), ('c2', 'Wholesale')) t(customer_id, segment);
"""
SHOWN = ["order_id", "customer_id", "amount", "region", "ordered"]
TOOLS = ["column_values", "describe_dataset", "query_catalog", "search_catalog"]
JOINED = """SELECT c.segment, sum(o.amount) AS total
FROM orders o JOIN customers c USING (customer_id)
GROUP BY ALL ORDER BY total DESC"""


class Catalog(Instance):
    """Two published datasets that share a key, and calls of their tools with an account's token."""

    def __init__(self, app, client):
        super().__init__(app, client)
        nodes = [{"id": name, "template": name, "params": {}} for name in ("orders", "customers")]
        files = {
            "flow.json": flow(self.project, *nodes),
            "templates/orders.sql": ORDERS,
            "templates/customers.sql": CUSTOMERS,
        }
        snapshot = self.projects.snapshot(self.main)
        self.projects.write(self.main, snapshot["revision"], {**snapshot["files"], **files})
        self.offer("orders", "Orders", SHOWN, ["email"], description="Confirmed sales, one row per order")
        self.offer("customers", "Customers", ["customer_id", "segment"], [])
        self.run()
        self.tokens = {}
        secret = app.state.auth.login("admin", app.state.auth.initial_password)
        self.headers["admin"] = {"cookie": f"duckpad_session={secret}"}

    def offer(self, node, name, shown, hidden, **options):
        response = self.publish(id=node, name=name, node=node, shown=shown, hidden=hidden, **options)
        assert response.status_code == 201, response.text

    def token(self, actor="reader", scope="catalog"):
        if (actor, scope) not in self.tokens:
            account = self.accounts[actor]
            created = self.app.state.auth.create_api_token(account, account["id"], "Chatbot", scope=scope)
            self.tokens[actor, scope] = created["token"]
        return self.tokens[actor, scope]

    def post(self, name, arguments, actor="reader", scope="catalog"):
        headers = {"Authorization": "Bearer " + self.token(actor, scope)}
        return self.client.post("/api/agent/tools/" + name, headers=headers, json=arguments)

    def tool(self, name, /, actor="reader", scope="catalog", **arguments):
        response = self.post(name, arguments, actor, scope)
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["ok"], answer
        return answer["result"]

    def refused(self, name, /, actor="reader", scope="catalog", **arguments):
        response = self.post(name, arguments, actor, scope)
        assert response.status_code == 200, response.text
        answer = response.json()
        assert not answer["ok"], answer
        return answer["error"]


@pytest.fixture
def catalog(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        yield Catalog(app, client)


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """An instance for tests that only read it."""
    app = create_app(tmp_path_factory.mktemp("catalog") / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        yield Catalog(app, client)


# Answering a business question


def test_a_chatbot_answers_a_question_that_joins_two_datasets(catalog):
    """A real MCP client, with the Catalog only token of a service account."""
    service = catalog.app.state.auth.create_user("chatbot", service=True)
    catalog.app.state.access.member(catalog.project, service["id"], "reader")
    admin = catalog.app.state.auth.public(catalog.store.find_user("admin"))
    token = catalog.app.state.auth.create_api_token(admin, service["id"], "Chatbot", scope="catalog")

    async def workflow(endpoint):
        headers = {"Authorization": "Bearer " + token["token"]}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=30) as client,
            Client(streamable_http_client(endpoint, http_client=client)) as session,
        ):
            assert session.session.instructions == mcp_server.CATALOG_INSTRUCTIONS
            assert [tool.name for tool in (await session.list_tools()).tools] == TOOLS

            async def tool(name, /, **arguments):
                value = await session.call_tool(name, arguments)
                assert not value.is_error, value
                return value.structured_content["result"]

            found = await tool("search_catalog", query="sales by customer segment")
            assert {item["dataset"] for item in found["items"]} == {"orders", "customers"}
            described = await tool("describe_dataset", dataset="orders")
            assert [column["name"] for column in described["columns"]] == SHOWN
            answer = await tool("query_catalog", sql=JOINED)
            assert [column["name"] for column in answer["columns"]] == ["segment", "total"]
            assert answer["rows"] == [["Retail", "120.00"], ["Wholesale", "90.00"]]
            assert (answer["sql"], answer["sql_author"]) == (JOINED, "agent")
            assert "no person checked" in answer["notice"]
            for name in ("list_projects", "read_flow", "request_run", "unknown"):
                refused = await session.call_tool(name, {})
                assert refused.is_error
                error = refused.structured_content["error"]
                assert (error["status"], error["message"]) == (403, CATALOG_ONLY)
            return answer

    with served(catalog.app) as address:
        answer = asyncio.run(workflow(address + "/api/agent/mcp"))
    orders = next(source for source in answer["datasets"] if source["dataset"] == "orders")
    data = catalog.view("owner", "orders")["data"]
    assert orders == {
        "dataset": "orders",
        "name": "Orders",
        "updated": data["updated"],
        "last_update_failed": None,
        "run": data["run"],
        "version": {"commit": data["commit"], "branch": "main"},
        "tests": {"state": "passed", "passed": 1, "warnings": []},
    }
    assert {source["dataset"] for source in answer["datasets"]} == {"orders", "customers"}


def test_every_agent_starts_a_business_question_with_the_catalog():
    for instructions in (mcp_server.INSTRUCTIONS, mcp_server.CATALOG_INSTRUCTIONS):
        assert instructions.index("search_catalog") < instructions.index("query_catalog")
    # Then the projects, which a Catalog only token cannot open.
    assert mcp_server.INSTRUCTIONS.index("query_catalog") < mcp_server.INSTRUCTIONS.index("list_projects")
    assert "list_projects" not in mcp_server.CATALOG_INSTRUCTIONS


def test_a_search_ranks_datasets_by_the_words_they_hold(shared):
    found = shared.tool("search_catalog", query="confirmed SALES per région")
    (item,) = found["items"]
    assert item["type"] == "dataset" and item["description"] == "Confirmed sales, one row per order"
    assert [column["name"] for column in item["matching_columns"]] == ["region"]
    everything = shared.tool("search_catalog", limit=1)
    assert everything["total"] == 2 and everything["next_offset"] == 1
    assert len(shared.tool("search_catalog", offset=1)["items"]) == 1
    nothing = shared.tool("search_catalog", query="zebra")
    assert nothing["items"] == [] and "Try other words" in nothing["note"]


def test_column_values_count_and_search_what_a_filter_needs(shared):
    values = shared.tool("column_values", dataset="orders", column="region")
    assert values["values"] == [{"value": "Bretagne", "rows": 3}, {"value": "Île-de-France", "rows": 3}]
    assert (values["distinct_count"], values["null_count"], values["truncated"]) == (2, 0, False)
    searched = shared.tool("column_values", dataset="orders", column="region", search="ILE")
    assert [item["value"] for item in searched["values"]] == ["Île-de-France"]
    dates = shared.tool("column_values", dataset="orders", column="ordered", limit=2)
    assert (dates["min"], dates["max"], dates["truncated"]) == ("2026-01-02", "2026-01-07", True)
    unknown = shared.refused("column_values", dataset="orders", column="emails")
    assert unknown["status"] == 422 and "order_id" in unknown["message"]


def test_answers_stay_bounded(shared):
    answer = shared.tool("query_catalog", sql="SELECT i, repeat('x', 9000) FROM range(1000) t(i)", limit=1000)
    assert answer["truncated"] and 1 <= len(answer["rows"]) <= 50
    assert all(len(row[1]) < 2100 for row in answer["rows"]) and len(json.dumps(answer)) < 30_000
    # One row can hold a whole column.
    nested = "SELECT list(i), map_from_entries([(i, i) FOR i IN range(9000)]) FROM range(300000) t(i)"
    ((items, pairs),) = shared.tool("query_catalog", sql=nested)["rows"]
    assert items == [*range(50), "… [299950 more]"] and pairs["…"] == "[8950 more]"
    wide = "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(60))
    assert "select at most 50" in shared.refused("query_catalog", sql=wide)["message"]


# Refused SQL


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT * FROM read_csv('/etc/passwd')", "read_csv"),
        ("SELECT * FROM '/etc/passwd'", "Unknown dataset"),
        ("ATTACH '/tmp/other.duckdb'", catalog_sql.SELECT_ONLY),
        ("COPY orders TO '/tmp/orders.csv'", catalog_sql.SELECT_ONLY),
        ("INSTALL httpfs", catalog_sql.SELECT_ONLY),
        ("LOAD httpfs", catalog_sql.SELECT_ONLY),
        ("SET threads = 1", catalog_sql.SELECT_ONLY),
        ("PRAGMA database_list", catalog_sql.SELECT_ONLY),
        ("CREATE TABLE mine AS SELECT 1", catalog_sql.SELECT_ONLY),
        ("DROP VIEW orders", catalog_sql.SELECT_ONLY),
        ("EXPLAIN SELECT 1", catalog_sql.SELECT_ONLY),
        ("SELECT 1; SELECT 2", catalog_sql.SELECT_ONLY),
        ("SELECT 1; ATTACH '/tmp/other.duckdb'", catalog_sql.SELECT_ONLY),
        ("FROM (PIVOT orders ON region USING sum(amount))", "A PIVOT must list its values"),
        ("FROM unnest((SELECT list(value) FROM duckdb_settings()))", "duckdb_settings"),
        ("DESCRIBE orders", "Use describe_dataset"),
        ("SELECT * FROM (SHOW TABLES)", "Use describe_dataset"),
        ("SELECT * FROM salaries", "Datasets you can query: customers, orders"),
        ("SELECT * FROM main.orders", "by its identifier alone"),
        ("SELECT * FROM information_schema.tables", "by its identifier alone"),
        ("SELECT * FROM sqlite_master", "Unknown dataset"),
        ("SELECT * FROM duckdb_databases()", "duckdb_databases"),
        ("SELECT * FROM duckdb_settings()", "duckdb_settings"),
        ("SELECT * FROM glob('/*')", "glob"),
        ("SELECT * FROM query('SELECT 1')", "query"),
        ("SELECT * FROM query_table('sqlite_master')", "query_table"),
        ("SELECT * FROM histogram(sqlite_master, sql)", "histogram"),
        ("SELECT * FROM postgres_scan('host=127.0.0.1', 'public', 't')", "postgres_scan"),
        ("SELECT current_setting('temp_directory')", "current_setting"),
        ("SELECT getenv('HOME')", "getenv"),
        ("SELECT * FROM orders WHERE order_id IN (SELECT 1 FROM duckdb_views())", "duckdb_views"),
        # Names that a query defines stay in their scope, and never open what they hide.
        (
            "WITH a AS (WITH sqlite_master AS (SELECT 1) SELECT * FROM sqlite_master) "
            "SELECT * FROM a, sqlite_master",
            "Unknown dataset",
        ),
        (
            "WITH sqlite_master AS (SELECT * FROM sqlite_master) SELECT * FROM sqlite_master",
            "Unknown dataset",
        ),
        ('WITH "\u017fqlite_master" AS (SELECT 1) SELECT * FROM sqlite_master', "Unknown dataset"),
    ],
)
def test_only_a_select_on_published_datasets_runs(shared, sql, message):
    error = shared.refused("query_catalog", sql=sql)
    assert error["status"] == 422 and message in error["message"], error


# Where a query can hold an expression; `@` reads the session.
POSITIONS = """
SELECT @
SELECT 'temp_directory'.current_setting()
SELECT system.main.current_setting('temp_directory')
SELECT upper(@)
SELECT [@], {'a': @}
SELECT CASE WHEN true THEN @ END
SELECT @::VARCHAR COLLATE NOCASE
SELECT list_transform([1], lambda x: @)
SELECT COLUMNS(lambda c: c = @) FROM orders
SELECT * REPLACE (@ AS region) FROM orders
SELECT DISTINCT ON (@) * FROM orders
SELECT string_agg(region, ',' ORDER BY @) FROM orders
SELECT count(*) FILTER (@ = '') FROM orders
SELECT sum(amount) OVER (PARTITION BY @) FROM orders
SELECT lag(region, 1, @) OVER (ORDER BY order_id) FROM orders
SELECT count(*) OVER w FROM orders WINDOW w AS (ORDER BY @)
SELECT 1 FROM orders JOIN customers ON @ = segment
SELECT 1 FROM orders WHERE region = @
SELECT 1 FROM orders GROUP BY ROLLUP (@)
SELECT region FROM orders GROUP BY region HAVING @ = ''
SELECT 1 FROM orders QUALIFY @ = ''
SELECT 1 FROM orders ORDER BY @
SELECT 1 FROM orders LIMIT length(@)
SELECT 1 FROM orders LIMIT 1 OFFSET length(@)
SELECT 1 FROM orders AT (VERSION => @)
SELECT 1 FROM orders, LATERAL (SELECT @)
SELECT 1 UNION ALL SELECT @
SELECT (SELECT @)
SELECT EXISTS (SELECT @)
VALUES (@)
FROM (PIVOT orders ON region IN (@) USING sum(amount))
FROM (PIVOT orders ON region IN ('Bretagne') USING any_value(@))
FROM (UNPIVOT orders ON (@) INTO NAME n VALUE v)
WITH a AS (SELECT @) SELECT 1
WITH RECURSIVE a AS (SELECT '' AS s UNION ALL SELECT @ FROM a) FROM a
FROM unnest([@])
FROM unnest((SELECT list(@)))
FROM range(length(@))
FROM generate_series(1, length(@))
FROM json_each(to_json(@))
FROM json_tree((SELECT to_json(@)))
""".strip().splitlines()


def test_an_expression_is_checked_wherever_a_query_holds_it():
    with duckdb.connect() as connection:

        def refusal(sql):
            serialized = connection.execute("SELECT json_serialize_sql($1)", [sql]).fetchone()[0]
            with pytest.raises((Problem, catalog_sql.UnknownRelation)) as refused:
                catalog_sql.check(serialized, ["orders", "customers"])
            return str(refused.value)

        for position in POSITIONS:
            sql = position.replace("@", "current_setting('temp_directory')")
            assert "The function current_setting is unknown" in refusal(sql), sql
        # A table function takes whole queries as arguments.
        for function in catalog_sql.TABLE_FUNCTIONS:
            assert refusal(f"FROM {function}((SELECT list(sql) FROM sqlite_master))") == "sqlite_master"
            assert "duckdb_settings" in refusal(
                f"FROM {function}((SELECT list(value) FROM duckdb_settings()))"
            )
            assert "query" in refusal(f"FROM {function}((SELECT list(o) FROM query('FROM orders') o))")


def test_sql_errors_tell_what_to_correct(shared):
    for sql, message in (
        ("SELECT regoin FROM orders", "region"),
        ("SELECT sum(region) FROM orders", "sum(VARCHAR)"),
        ("SELEC 1", "Parser Error"),
        ("SELECT customer_id FROM orders JOIN customers ON true", "Ambiguous"),
    ):
        error = shared.refused("query_catalog", sql=sql)
        assert (error["status"], error["details"]["code"]) == (422, "sql_error"), error
        assert message in error["message"]
        assert str(shared.store.home) not in error["message"]
    assert "one SELECT" in shared.refused("query_catalog")["message"]


def test_an_excluded_column_is_unknown_to_every_tool(shared):
    error = shared.refused("query_catalog", sql="SELECT email FROM orders")
    unknown = shared.refused("query_catalog", sql="SELECT absent FROM orders")
    assert "example.test" not in json.dumps(error)
    # The same answer as for a column that never existed.
    assert error["message"].replace("email", "absent").splitlines()[0] == unknown["message"].splitlines()[0]
    assert '"email"' not in unknown["message"]
    assert "email" not in json.dumps(shared.tool("describe_dataset", dataset="orders"))
    assert "email" not in json.dumps(shared.tool("query_catalog", sql="SELECT * FROM orders"))
    assert shared.tool("search_catalog", query="email")["items"] == []
    assert shared.refused("column_values", dataset="orders", column="email")["status"] == 422


def test_allowed_functions_only_compute_values():
    """DuckDB marks what depends on more than its arguments; a new version may add some."""
    with duckdb.connect() as connection:
        known = connection.execute(
            "SELECT DISTINCT function_name, function_type, stability, has_side_effects FROM duckdb_functions()"
        ).fetchall()
    volatile = {name for name, _, stability, effects in known if effects or stability == "VOLATILE"}
    assert volatile & catalog_sql.FUNCTIONS <= {"gen_random_uuid", "random", "uuid", "uuidv4", "uuidv7"}
    assert not {name for name, kind, *_ in known if kind == "pragma"} & catalog_sql.FUNCTIONS
    names = catalog_sql.FUNCTIONS | catalog_sql.TABLE_FUNCTIONS
    assert not [name for name in names if name.startswith(("duckdb_", "pragma_", "read_", "current_set"))]


# Limits


def test_a_query_that_is_too_long_stops_and_leaves_runs_alone(catalog, monkeypatch):
    monkeypatch.setattr(catalog_sql, "QUERY_TIMEOUT", 3.0)
    endless = "SELECT count(*) FROM range(10000000) a, range(10000000) b WHERE a.range + b.range = 7"
    catalog.token()
    with ThreadPoolExecutor(1) as pool:
        query = pool.submit(catalog.refused, "query_catalog", sql=endless)
        launched = catalog.engine.launch(catalog.main, "prod")
        error = query.result(20)
    assert (error["status"], error["details"]["code"]) == (422, "query_timeout")
    assert join_run(catalog.store, launched["id"])["status"] == "success"
    # Its worker, its files and its place are free again.
    queries = catalog.engine.agent_catalog.queries
    assert list(queries.directory.iterdir()) == []
    assert all(queries.slots.acquire(blocking=False) for _ in range(catalog_sql.MAX_QUERIES))
    queries.slots.release(catalog_sql.MAX_QUERIES)
    monkeypatch.undo()
    assert catalog.tool("query_catalog", sql=JOINED)["rows"]


def test_memory_and_concurrent_queries_are_limited(catalog, monkeypatch):
    hungry = "SELECT list(i || 'abcdefghijklmnopqrstuvwxyz') FROM range(60000000) t(i)"
    error = catalog.refused("query_catalog", sql=hungry)
    assert error["details"]["code"] == "query_out_of_memory"
    monkeypatch.setattr(catalog_sql, "QUEUE_WAIT", 0.1)
    slots = catalog.engine.agent_catalog.queries.slots
    for _ in range(catalog_sql.MAX_QUERIES):
        slots.acquire()
    try:
        assert catalog.refused("query_catalog", sql=JOINED)["status"] == 429
    finally:
        slots.release(catalog_sql.MAX_QUERIES)


def test_a_query_reads_one_copy_while_runs_replace_it(catalog):
    stop, failures = threading.Event(), []

    def ask():
        while not stop.is_set():
            answer = catalog.tool("query_catalog", sql=JOINED)
            if answer["rows"] != [["Retail", "120.00"], ["Wholesale", "90.00"]]:
                failures.append(answer)

    catalog.token()
    with ThreadPoolExecutor(1) as pool:
        asked = pool.submit(ask)
        try:
            for index in range(3):
                snapshot = catalog.projects.snapshot(catalog.main)
                # The same rows from another query: the run writes a new copy.
                sql = ORDERS.replace("t(i);", f"t(i) WHERE i > -{index};", 1)
                files = {**snapshot["files"], "templates/orders.sql": sql}
                catalog.projects.write(catalog.main, snapshot["revision"], files)
                catalog.run()
        finally:
            stop.set()
        asked.result(30)
    assert not failures


# Rights


def test_rights_are_checked_at_every_call(catalog):
    calls = [
        ("describe_dataset", {"dataset": "orders"}),
        ("column_values", {"dataset": "orders", "column": "region"}),
        ("query_catalog", {"sql": "SELECT count(*) FROM orders"}),
    ]

    def statuses():
        return [catalog.refused(name, **arguments)["status"] for name, arguments in calls]

    for name, arguments in calls:
        catalog.tool(name, **arguments)
    catalog.app.state.access.member(catalog.project, catalog.accounts["reader"]["id"], None)
    assert statuses() == [404, 404, 422]
    assert catalog.tool("search_catalog")["items"] == []
    # Open to everyone, then closed again.
    for access, readable in (("everyone", True), ("members", False)):
        assert catalog.change("admin", "orders", access=access).is_success
        assert bool(catalog.tool("search_catalog")["items"]) is readable
        if readable:
            assert "project" not in catalog.tool("describe_dataset", dataset="orders")
            assert catalog.tool("query_catalog", sql="SELECT count(*) FROM orders")["rows"] == [[6]]
    assert statuses() == [404, 404, 422]
    # Unpublished, for the project's own editor.
    editor = {"actor": "editor"}
    assert catalog.tool("query_catalog", **editor, sql="SELECT count(*) FROM customers")["rows"] == [[2]]
    catalog.call("DELETE", "/published-datasets/customers")
    assert "customers" in catalog.refused("query_catalog", **editor, sql=JOINED)["message"]
    # A disabled account.
    catalog.call("PATCH", f"/users/{catalog.accounts['editor']['id']}", {"active": False}, "admin")
    assert catalog.post("search_catalog", {}, "editor").status_code == 401


def test_a_column_excluded_while_a_query_reads_it_is_not_answered(catalog, monkeypatch):
    run = catalog_sql.SealedQueries.run

    def closing(queries, *args):
        answer = run(queries, *args)
        response = catalog.change(
            dataset="orders",
            shown=[name for name in SHOWN if name != "region"],
            hidden=["email", "region"],
        )
        assert response.is_success, response.text
        return answer

    monkeypatch.setattr(catalog_sql.SealedQueries, "run", closing)
    assert catalog.refused("query_catalog", sql="SELECT region FROM orders")["status"] == 409


def test_a_dataset_out_of_reach_is_never_told_apart_from_an_unknown_one(shared):
    outsider = {"actor": "outsider"}
    assert shared.tool("search_catalog", **outsider, query="orders") == {
        "items": [],
        "total": 0,
        "next_offset": None,
        "note": "No published dataset matches. Try other words, or an empty query to list them all.",
    }
    for name, arguments in (
        ("describe_dataset", {"dataset": "{}"}),
        ("column_values", {"dataset": "{}", "column": "region"}),
        ("query_catalog", {"sql": "SELECT * FROM {}"}),
    ):
        hidden, unknown = (
            json.dumps(
                shared.refused(name, **outsider, **{k: v.format(dataset) for k, v in arguments.items()})
            )
            for dataset in ("orders", "absent")
        )
        assert hidden.replace("orders", "absent") == unknown
        assert "customers" not in hidden


def test_a_catalog_token_opens_its_four_tools_only(shared):
    headers = {"Authorization": "Bearer " + shared.token()}
    listed = shared.client.get("/api/agent/tools", headers=headers).json()
    assert [tool["name"] for tool in listed] == TOOLS == sorted(agent_tools.CATALOG_TOOLS)
    for name in [*(set(agent_tools.TOOLS) - set(TOOLS)), "unknown"]:
        response = shared.post(name, {})
        assert (response.status_code, response.json()["error"]) == (403, CATALOG_ONLY), name
    # The other tokens open these tools among all the others.
    for scope in ("agent", "full"):
        assert shared.tool("query_catalog", scope=scope, sql="SELECT count(*) FROM orders")["rows"] == [[6]]
        assert shared.tool("list_projects", scope=scope)["items"]


# The instance switch


def test_the_switch_stops_sql_and_nothing_else(catalog):
    assert catalog.request("GET", "/agent-sql").status_code == 403
    assert catalog.request("PUT", "/agent-sql", {"enabled": False}).status_code == 403
    assert catalog.call("GET", "/agent-sql", actor="admin") == {"enabled": True}
    assert catalog.call("PUT", "/agent-sql", {"enabled": False}, "admin") == {"enabled": False}
    error = catalog.refused("query_catalog", sql=JOINED)
    assert (error["status"], error["details"]["code"]) == (403, "agent_sql_off")
    assert "Instance settings" in error["message"]
    assert catalog.tool("search_catalog")["total"] == 2
    assert catalog.tool("column_values", dataset="orders", column="region")["values"]
    catalog.call("PUT", "/agent-sql", {"enabled": True}, "admin")
    assert catalog.tool("query_catalog", sql=JOINED)["rows"]


# The assistant


def conversation(catalog, actor, project=None, earlier=()):
    account = catalog.app.state.auth.public(catalog.store.get("user", catalog.accounts[actor]["id"]))
    policy = {"enabled": True, "revision": "r", "allow_data": True, "max_rows": 50}
    return Dependencies(
        services=catalog.services,
        auth=SimpleNamespace(check=lambda _token: account),
        token="session",
        configuration=SimpleNamespace(get=lambda: policy, secrets=list),
        revision="r",
        context={"project": project} if project else {},
        earlier=list(earlier),
    )


def test_a_conversation_needs_access_to_the_datasets_it_read(catalog):
    from duckpad.assistant.catalog import query_catalog

    def ask(deps, sql=JOINED):
        query_catalog(SimpleNamespace(deps=deps, tool_call_id="call"), sql=sql)
        return deps.turn_reads()

    reads = ask(conversation(catalog, "reader", catalog.project))
    assert sorted(read["dataset"] for read in reads) == ["customers", "orders"]
    assert all(read["project"] == catalog.project for read in reads)
    later = conversation(catalog, "reader", catalog.project, reads)
    later.check()
    # The members of the open project may see it all; those of another one may not.
    assert not later.read_outside()
    other = catalog.call("POST", "/projects", {"name": "Other"}, "reader")
    assert conversation(catalog, "reader", other["project"], reads).read_outside()
    catalog.app.state.access.member(catalog.project, catalog.accounts["reader"]["id"], None)
    with pytest.raises(Problem, match=LOST_ACCESS):
        conversation(catalog, "reader", other["project"], reads).check()


def test_a_conversation_needs_access_to_the_connections_it_read(catalog, monkeypatch):
    names = [f"connection_{index}" for index in range(20)]
    for name in names:
        record = {"id": name, "name": name, "connector": "postgres", "environments": {}, "secret_fields": []}
        catalog.store.put("connection", name, record)
    access = catalog.app.state.access.record(catalog.project)
    catalog.store.put("access", catalog.project, {**access, "connections": names})
    listed, visible = [], catalog.engine.data_catalog.visible_connections
    monkeypatch.setattr(
        catalog.engine.data_catalog,
        "visible_connections",
        lambda user: listed.append(user["id"]) or visible(user),
    )
    later = conversation(catalog, "reader", catalog.project, [{"connection": name} for name in names])
    later.check()
    # Each tool call checks several times: the cost does not grow with what a search listed.
    assert len(listed) == 1
    catalog.store.put("access", catalog.project, {**access, "connections": names[1:]})
    with pytest.raises(Problem, match=LOST_ACCESS):
        later.check()


def test_a_conversation_never_names_the_project_of_a_dataset_to_an_outsider(catalog):
    from duckpad.assistant.catalog import describe_dataset

    assert catalog.change("admin", "orders", access="everyone").is_success
    deps = conversation(catalog, "outsider")
    describe_dataset(SimpleNamespace(deps=deps, tool_call_id="call"), "orders")
    assert deps.turn_reads() == [{"dataset": "orders"}]
