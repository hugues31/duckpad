"""Measures, relationships and vocabulary of published datasets: files, queries, checks and merges."""

import json
from urllib.parse import urlencode

import duckdb
import pytest
from fastapi.testclient import TestClient
from helpers import join_run
from test_agent_catalog import Catalog
from test_published_datasets import flow

from duckpad import measures, schema_impact, semantics
from duckpad.app import create_app
from duckpad.bundle import bundle_to_files, files_to_bundle
from duckpad.column_references import projection_names, query_tree
from duckpad.components import group, import_definition, reconcile_documentation
from duckpad.merge import conflict_details, merge_files
from duckpad.semantic_suggestions import canonical, measure_key
from duckpad.util import Problem, dumps

SALES = """-- @label Order margin
-- @output result
SELECT i AS order_id,
       CASE WHEN i % 4 = 0 THEN 'c3' WHEN i % 3 = 0 THEN 'c2' WHEN i % 11 = 0 THEN NULL ELSE 'c1' END AS customer_id,
       'buyer' || i || '@example.test' AS email,
       (100 + i * 7 % 90)::DECIMAL(12, 2) AS revenue,
       (20 + i * 3 % 25)::DECIMAL(12, 2) AS margin,
       DATE '2026-05-20' + (i * 2)::INT AS order_date
FROM (SELECT unnest(generate_series(1, 100)) AS i) t;
-- @test order_id_unique
SELECT order_id FROM {{ result }} GROUP BY order_id HAVING COUNT(*) > 1;
"""
CLIENTS = """-- @label Customers
-- @output result
SELECT * FROM (VALUES ('c1', 'Retail', 'Lyon'), ('c2', 'Wholesale', 'Paris'), ('c3', 'Retail', 'Nice'))
    t(customer_id, segment, city);
"""
VISITS = """-- @label Visits
-- @output result
SELECT * FROM (VALUES ('c1', 'web'), ('c1', 'store'), ('c2', 'web')) t(customer_id, place);
"""
BY_SEGMENT = """-- @label Margin by segment
-- @input sales
-- @output result
SELECT customer_id, SUM(revenue) AS revenue, SUM(margin) AS margin, COUNT(*) AS orders,
       SUM(margin) / SUM(revenue) AS margin_rate, MIN(order_date) AS first_order
FROM {{ sales }} GROUP BY customer_id;
"""
SHOWN = ["order_id", "customer_id", "revenue", "margin", "order_date"]
SEMANTICS = {
    "sales:result": {
        "measures": [
            {
                "name": "revenue",
                "formula": "SUM(revenue)",
                "description": "Billed amount, before tax",
                "format": "EUR",
                "synonyms": ["turnover", "sales"],
            },
            {
                "name": "margin_rate",
                "formula": "SUM(margin) / SUM(revenue)",
                "description": "Share of the revenue that is kept",
                "format": "percent",
            },
            {"name": "orders", "formula": "COUNT(*)"},
        ],
        "relationships": [
            {"name": "customers", "dataset": "customers", "columns": {"customer_id": "customer_id"}}
        ],
        "grain": ["order_id"],
        "date": "order_date",
        "synonyms": ["profitability"],
        "notes": "Refunds are left out.",
    }
}


def edge(source, target, handle):
    return {
        "id": f"{source}_{target}",
        "source": source,
        "target": target,
        "source_handle": "result",
        "target_handle": handle,
    }


class Sales(Catalog):
    """A dataset of sales with measures, its customers, and visits that repeat a customer."""

    def __init__(self, app, client):
        super(Catalog, self).__init__(app, client)
        names = ("sales", "customers", "visits", "by_segment")
        self.templates = {"sales": SALES, "customers": CLIENTS, "visits": VISITS, "by_segment": BY_SEGMENT}
        nodes = [{"id": name, "template": name, "params": {}} for name in names]
        self.save(
            {
                "flow.json": flow(self.project, *nodes, edges=[edge("sales", "by_segment", "sales")]),
                "semantics.json": dumps(SEMANTICS),
                **{f"templates/{name}.sql": text for name, text in self.templates.items()},
            }
        )
        self.offer("sales", "Order margin", SHOWN, ["email"])
        self.offer("customers", "Customers", ["customer_id", "segment", "city"], [])
        self.offer("visits", "Visits", ["customer_id", "place"], [])
        self.run()
        self.tokens = {}

    def save(self, files, worktree=None):
        worktree = worktree or self.main
        snapshot = self.projects.snapshot(worktree)
        return self.projects.write(worktree, snapshot["revision"], {**snapshot["files"], **files})

    def define(self, worktree=None, **changes):
        """Change the definitions of the sales, in the project files."""
        return self.save(
            {"semantics.json": dumps({"sales:result": {**SEMANTICS["sales:result"], **changes}})}, worktree
        )

    def query(self, actor="reader", **arguments):
        return self.tool("query_catalog", actor, dataset="sales", **arguments)

    def by_hand(self, sql):
        """The rows of the same question in SQL written by hand, on the results of the run."""
        names = {"sales": SALES, "customers": CLIENTS}
        with duckdb.connect() as db:
            for name, text in names.items():
                body = text.split("-- @output result\n")[1].split(";")[0]
                db.execute(f"CREATE TABLE {name} AS {body}")
            return json.loads(json.dumps(db.execute(sql).fetchall(), default=str))

    def editor(self, node="sales", worktree=None, actor="editor"):
        return self.call("GET", f"/worktrees/{worktree or self.main}/semantics?node={node}", actor=actor)

    def check(self, kind, actor="editor", worktree=None, **data):
        path = f"/worktrees/{worktree or self.main}/semantics/{kind}"
        return self.request("POST", path, {"node": "sales", **data}, actor)


@pytest.fixture
def sales(tmp_path):
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        yield Sales(app, client)


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """An instance for tests that only read it."""
    app = create_app(tmp_path_factory.mktemp("semantics") / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        yield Sales(app, client)


# Computing measures


def test_a_ratio_by_a_joined_column_over_a_quarter_takes_one_call(shared):
    answer = shared.query(
        measures=["margin_rate"],
        group_by=["customers.segment"],
        period={"start": "2026-07-01", "end": "2026-09-30"},
        order=[["margin_rate", "desc"]],
    )
    expected = shared.by_hand(
        """SELECT c.segment, SUM(s.margin) / SUM(s.revenue) AS rate FROM sales s
           LEFT JOIN customers c ON s.customer_id = c.customer_id
           WHERE s.order_date BETWEEN DATE '2026-07-01' AND DATE '2026-09-30'
           GROUP BY 1 ORDER BY 2 DESC"""
    )
    assert [column["name"] for column in answer["columns"]] == ["customers.segment", "margin_rate"]
    assert answer["rows"] == expected
    # Orders without a customer keep their own group: no row is lost by following a relationship.
    assert {row[0] for row in answer["rows"]} == {"Retail", "Wholesale", None}
    assert answer["measures"] == [
        {
            "name": "margin_rate",
            "formula": "SUM(margin) / SUM(revenue)",
            "description": "Share of the revenue that is kept",
            "format": "percent",
        }
    ]
    assert answer["relationships"][0]["dataset"] == "customers"
    assert answer["sql_author"] == "duckpad" and "notice" not in answer
    assert {source["dataset"] for source in answer["datasets"]} == {"sales", "customers"}
    assert all(source["updated"] for source in answer["datasets"])


def test_groups_filters_periods_and_order(shared):
    months = shared.query(measures=["revenue", "orders"], group_by=["order_date:month"])
    assert months["rows"] == shared.by_hand(
        "SELECT date_trunc('month', order_date)::DATE, SUM(revenue), COUNT(*) FROM sales GROUP BY 1 ORDER BY 1"
    )
    filters = [
        {"column": "customers.city", "op": "in", "value": ["Lyon", "Paris"]},
        {"column": "revenue", "op": ">=", "value": 120},
        {"column": "customers.segment", "op": "contains", "value": "WHOLE"},
        {"column": "order_id", "op": "!=", "value": 3},
        {"column": "customer_id", "op": "is_not_null"},
    ]
    filtered = shared.query(measures=["orders", "revenue"], filters=filters)
    assert filtered["rows"] == shared.by_hand(
        """SELECT COUNT(*), SUM(revenue) FROM sales JOIN customers USING (customer_id)
           WHERE city IN ('Lyon', 'Paris') AND revenue >= 120 AND segment = 'Wholesale' AND order_id <> 3"""
    )
    # The last day counts whole, and one bound is enough.
    day = shared.query(measures=["orders"], period={"start": "2026-06-01", "end": "2026-06-01"})
    assert day["rows"] == [[1]]
    since = shared.query(measures=["orders"], period={"start": "2026-06-01"})
    assert since["rows"] == shared.by_hand("SELECT COUNT(*) FROM sales WHERE order_date >= '2026-06-01'")
    # Names ignore case, limit tells that there is more, and nothing found says so.
    top = shared.query(measures=["Orders"], group_by=["Customer_ID"], order=[["orders", "desc"]], limit=1)
    assert len(top["rows"]) == 1 and top["truncated"]
    ranked = shared.query(measures=["Orders"], group_by=["Customer_ID"], order=[["Customer_ID", "desc"]])
    assert [row[0] for row in ranked["rows"]] == ["c3", "c2", "c1", None]
    # An open end is often written as the last day of the calendar.
    assert shared.query(measures=["orders"], period={"end": "9999-12-31"})["rows"] == [[100]]
    none = shared.query(measures=["revenue"], filters=[{"column": "customer_id", "value": "nobody"}])
    assert none["rows"] == [[None]] and "column_values" in none["note"]


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        ({"measures": ["profit"]}, ["no measure profit", "revenue, margin_rate, orders"]),
        ({}, ["Name the measures"]),
        (
            {"measures": ["orders"], "group_by": ["email"]},
            ["no column email", "customers.<column of customers>"],
        ),
        ({"measures": ["orders"], "group_by": ["customers.age"]}, ["customers has no column age", "segment"]),
        ({"measures": ["orders"], "group_by": ["customer_id:month"]}, ["only a date"]),
        ({"measures": ["orders"], "filters": [{"column": "orders", "value": 3}]}, ["is a measure"]),
        ({"measures": ["orders"], "filters": [{"column": "customer_id", "value": None}]}, ["is_null"]),
        (
            {"measures": ["orders"], "filters": [{"column": "customer_id", "op": "in", "value": "c1"}]},
            ["list"],
        ),
        ({"measures": ["orders"], "period": {"start": "Q3"}}, ["2026-07-01"]),
        ({"measures": ["orders"], "period": {"start": "2026-09-01", "end": "2026-07-01"}}, ["before"]),
        ({"measures": ["orders"], "period": {"start": "2026-07-01", "column": "revenue"}}, ["needs a date"]),
        ({"measures": ["orders"], "order": [["revenue", "desc"]]}, ["Order by", "orders"]),
        ({"measures": ["orders"], "sql": "SELECT 1"}, ["either sql alone"]),
    ],
)
def test_a_request_that_cannot_be_answered_says_what_to_change(shared, arguments, words):
    error = json.dumps(shared.refused("query_catalog", dataset="sales", **arguments))
    assert all(word in error for word in words), error


def test_values_are_data_and_never_sql(shared):
    hostile = "c1' OR 1=1 --"
    answer = shared.query(measures=["orders"], filters=[{"column": "customer_id", "value": hostile}])
    assert answer["rows"] == [[0]]
    answer = shared.query(
        measures=["orders"], filters=[{"column": "customer_id", "op": "contains", "value": "') OR (1=1"}]
    )
    assert answer["rows"] == [[0]]


def test_measures_stay_available_without_agent_sql(sales):
    admin = sales.app.state.auth
    sales.headers["admin"] = {"cookie": f"duckpad_session={admin.login('admin', admin.initial_password)}"}
    sales.engine.agent_catalog.configure(False)
    assert sales.query(measures=["orders"])["rows"] == [[100]]
    assert "turned off" in json.dumps(sales.refused("query_catalog", sql="SELECT count(*) FROM sales"))


def test_sql_stays_available_and_is_told_apart(shared):
    answer = shared.tool("query_catalog", sql="SELECT count(*) AS n FROM sales")
    assert answer["rows"] == [[100]] and answer["sql_author"] == "agent" and answer["notice"]


# Relationships


def test_a_relationship_that_repeats_rows_is_refused(sales):
    repeating = {"name": "visits", "dataset": "visits", "columns": {"customer_id": "customer_id"}}
    refused = sales.check("relationship", dataset="visits", columns=repeating["columns"])
    assert refused.status_code == 422
    assert refused.json()["detail"] == {
        "code": "relationship_repeats_rows",
        "dataset": "Visits",
        "columns": ["customer_id"],
        "count": 1,
    }
    # Written in the file all the same, no query follows it.
    sales.define(relationships=[repeating])
    error = json.dumps(
        sales.refused("query_catalog", dataset="sales", measures=["revenue"], group_by=["visits.place"])
    )
    assert "Visits has several rows for 1 values of customer_id" in error
    assert sales.query(measures=["orders"])["rows"] == [[100]]


def test_the_match_of_a_relationship_is_measured_on_the_copies(sales):
    checked = sales.check("relationship", dataset="customers", columns={"customer_id": "customer_id"})
    assert checked.status_code == 200, checked.text
    matched = sales.by_hand("SELECT count(*) FROM sales WHERE customer_id IS NOT NULL")[0][0]
    assert (checked.json()["rows"], checked.json()["matched"]) == (100, matched)
    types = sales.check("relationship", dataset="customers", columns={"order_id": "customer_id"})
    assert types.json()["detail"]["code"] == "relationship_types"
    absent = sales.check("relationship", dataset="customers", columns={"customer_id": "age"})
    assert absent.json()["detail"]["code"] == "relationship_unknown_column"


def test_a_relationship_to_a_closed_dataset_does_not_appear(sales):
    """Another project's dataset, which its members alone can read."""
    other = sales.call("POST", "/projects", {"name": "Finance"})
    files = {
        "flow.json": flow(other["project"], {"id": "budget", "template": "budget", "params": {}}),
        "templates/budget.sql": "-- @label Budget\n-- @output result\nSELECT 'c1' AS customer_id, 5 AS budget;\n",
    }
    sales.save(files, other["id"])
    data = {
        "id": "budget",
        "name": "Budget",
        "node": "budget",
        "shown": ["customer_id", "budget"],
        "hidden": [],
    }
    assert sales.request("POST", f"/projects/{other['project']}/published-datasets", data).status_code == 201
    sales.run(other["id"])
    link = {"name": "budget", "dataset": "budget", "columns": {"customer_id": "customer_id"}}
    sales.define(relationships=[*SEMANTICS["sales:result"]["relationships"], link])
    group = {"measures": ["orders"], "group_by": ["budget.budget"]}
    # The owner reads both projects: a relationship can lead to another one.
    assert len(sales.query("owner", **group)["rows"]) == 2
    assert {r["name"] for r in sales.tool("describe_dataset", "owner", dataset="sales")["relationships"]} == {
        "customers",
        "budget",
    }
    # The reader is told nothing of it, whatever they ask.
    for answer in (
        sales.tool("describe_dataset", dataset="sales"),
        sales.call("GET", "/published-datasets/sales", actor="reader"),
        sales.refused("query_catalog", dataset="sales", **group),
    ):
        text = json.dumps(answer).replace("budget.budget", "")
        assert "budget" not in text.casefold(), text
    # An editor who cannot read it sees the same words as for a dataset that does not exist.
    problem = sales.editor()["problems"][0]
    sales.define(relationships=[{**link, "dataset": "nothing"}])
    assert sales.editor()["problems"][0]["text"] == problem["text"].replace("budget", "nothing")


# Checking definitions


@pytest.mark.parametrize(
    ("formula", "code"),
    [
        ("SUM(email)", "formula_excluded_column"),
        ("MAX(length(EMAIL))", "formula_excluded_column"),
        ("MAX(email->'$.domain')", "formula_excluded_column"),
        ("SUM(nothing)", "formula_unknown_column"),
        ("revenue", "formula_not_aggregate"),
        ("SUM(revenue) / revenue", "formula_bare_column"),
        ("(SELECT 1)", "formula_construct"),
        ("SUM((SELECT 1))", "formula_construct"),
        ("SUM(revenue) FROM customers", "formula_refused"),
        ("SUM(revenue)) FROM customers WHERE (1 = 1", "formula_construct"),
        ("SUM(revenue) OVER ()", "formula_construct"),
        ("COUNT(COLUMNS(*))", "formula_construct"),
        ("SUM(#1)", "formula_construct"),
        ("SUM($1)", "formula_construct"),
        ("MAX(getenv('HOME'))", "formula_function"),
        ("COUNT(read_text('/etc/passwd'))", "formula_function"),
        ("SUM(SUM(revenue))", "formula_refused"),
        ("SUM(customer_id)", "formula_refused"),
        ("SUM(revenue", "formula_refused"),
        ("", "formula_not_aggregate"),
    ],
)
def test_a_formula_is_one_aggregate_on_the_shown_columns(shared, formula, code):
    refused = shared.check("measure", formula=formula)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == code, refused.text


def test_a_checked_formula_shows_its_value_on_demand(shared):
    checked = shared.check("measure", formula="SUM(margin) / SUM(revenue) -- the rate").json()
    assert checked == {"columns": ["margin", "revenue"], "type": "DOUBLE", "new": []}
    valued = shared.check("measure", formula="SUM(margin) / SUM(revenue) -- the rate", compute=True).json()
    assert [[valued["value"]]] == shared.by_hand("SELECT SUM(margin) / SUM(revenue) FROM sales")
    assert valued["rows"] == 100 and valued["updated"]
    # Lambda parameters and fields of a structure are not columns.
    lists = "list_sum(list_transform(list(revenue), lambda amount: amount * 2))"
    assert shared.check("measure", formula=lists).json()["columns"] == ["revenue"]
    # An arrow reads a field of a document: what is on its left is a column.
    document = "SUM((details->'price')::INTEGER)"
    assert measures.columns_read(document, ["details"]) == ["details"]
    assert measures.value_type(document, {"details": "JSON"}) == "HUGEINT"


def test_only_editors_check_formulas(shared):
    """DuckDB computes the constants of a formula while it checks it, on the server."""
    assert shared.check("measure", actor="reader", formula="COUNT(*)").status_code == 403


def test_a_search_reads_the_definitions_of_each_dataset_once(shared, monkeypatch):
    read, definitions = [], shared.engine.published_datasets.definitions
    monkeypatch.setattr(
        shared.engine.published_datasets,
        "definitions",
        lambda record: read.append(record["id"]) or definitions(record),
    )
    assert shared.tool("search_catalog", query="turnover")["items"]
    assert sorted(read) == ["customers", "sales", "visits"]


def test_a_measure_on_an_excluded_column_is_never_computed(sales):
    """Written by hand in the file: readers do not see it, and members learn why."""
    secret = {"name": "domains", "formula": "COUNT(DISTINCT split_part(email, '@', 2))"}
    field = {"name": "providers", "formula": "COUNT(DISTINCT email->'$.provider')"}
    sales.define(measures=[*SEMANTICS["sales:result"]["measures"], secret, field])
    described = sales.tool("describe_dataset", dataset="sales")
    assert {"domains", "providers"}.isdisjoint(measure["name"] for measure in described["measures"])
    assert "domains" not in json.dumps(sales.tool("search_catalog", query="domains"))
    member = json.dumps(sales.refused("query_catalog", dataset="sales", measures=["domains"]))
    assert "does not show the column email" in member
    sales.call(
        "PATCH",
        "/published-datasets/sales",
        {"revision": sales.call("GET", "/published-datasets/sales")["revision"], "access": "everyone"},
    )
    outsider = json.dumps(sales.refused("query_catalog", "outsider", dataset="sales", measures=["domains"]))
    assert "no measure domains" in outsider and "email" not in outsider
    problems = sales.call("GET", f"/worktrees/{sales.main}", actor="reader")["warnings"]
    assert [p["message"] for p in problems] == [
        f"Measure {name} of Order margin uses the column email, which the catalog does not show"
        for name in ("domains", "providers")
    ]


def test_a_definition_of_a_column_that_is_gone_is_a_problem_of_the_project(sales):
    sales.save({"templates/sales.sql": SALES.replace("AS margin", "AS profit")})
    problems = sales.call("GET", f"/worktrees/{sales.main}", actor="reader")["warnings"]
    assert [(p["file"], p["node"], p["message"]) for p in problems] == [
        (
            "semantics.json",
            "sales",
            "Measure margin_rate of Order margin uses the column margin, which the output no longer has",
        )
    ]
    # The copy still has the column: its readers keep the measure until the next run.
    assert sales.query(measures=["margin_rate"])["rows"]


@pytest.mark.parametrize(
    ("entry", "words"),
    [
        ({"measures": {}}, "must be a list"),
        ({"measures": [{"name": "1st", "formula": "COUNT(*)"}]}, "starts with a letter"),
        ({"measures": [{"name": "a", "formula": " "}]}, "formula of measure a"),
        (
            {"measures": [{"name": "a", "formula": "COUNT(*)"}, {"name": "A", "formula": "SUM(x)"}]},
            "distinct",
        ),
        ({"measures": [{"name": "a", "formula": "COUNT(*)", "format": "euros"}]}, "currency"),
        ({"relationships": [{"name": "a", "dataset": "A b", "columns": {"x": "y"}}]}, "identifier"),
        ({"relationships": [{"name": "a", "dataset": "b", "columns": {}}]}, "match columns"),
        ({"grain": ["a", "a"]}, "once"),
        ({"synonyms": [""]}, "synonyms"),
        ({"notes": 3}, "notes"),
        ([], "must be an object"),
    ],
)
def test_an_invalid_file_is_explained(entry, words):
    bundle = files_to_bundle({"flow.json": "{}", "semantics.json": dumps({"a:result": entry})})
    (problem,) = semantics.problems(bundle)
    assert problem["file"] == "semantics.json" and words in problem["message"]
    # Its content stays as written.
    assert bundle_to_files(bundle)["semantics.json"] == dumps({"a:result": entry})


# When a change reaches readers


def test_a_measure_follows_the_calculation_it_describes(sales):
    """At once while main computes the copy in the same way, otherwise with the next update."""
    renamed = [{"name": "turnover", "formula": "SUM(revenue)"}]
    sales.define(measures=renamed)
    assert [m["name"] for m in sales.tool("describe_dataset", dataset="sales")["measures"]] == ["turnover"]
    # The calculation changes with its definition: readers keep those of the version behind the copy.
    sales.save(
        {
            "templates/sales.sql": SALES.replace("i * 7", "i * 9"),
            "semantics.json": dumps(
                {"sales:result": {"measures": [{"name": "total", "formula": "SUM(revenue)"}]}}
            ),
        }
    )
    assert [m["name"] for m in sales.tool("describe_dataset", dataset="sales")["measures"]] == [
        "revenue",
        "margin_rate",
        "orders",
    ]
    sales.run()
    assert [m["name"] for m in sales.tool("describe_dataset", dataset="sales")["measures"]] == ["total"]


def test_agents_and_people_read_the_same_definitions(shared):
    described = shared.tool("describe_dataset", dataset="sales")
    page = shared.call("GET", "/published-datasets/sales", actor="reader")
    assert described["measures"] == page["measures"]
    assert described["relationships"] == page["relationships"]
    assert described["relationships"][0] == {
        "name": "customers",
        "dataset": "customers",
        "dataset_name": "Customers",
        "columns": {"customer_id": "customer_id"},
    }
    assert (described["grain"], described["default_date"]) == (["order_id"], "order_date")
    assert described["synonyms"] == ["profitability"] and described["notes"] == "Refunds are left out."
    # A search reads the measures, their synonyms and the other names of the dataset.
    for words in ("turnover", "billed amount", "profitability", "refunds"):
        assert shared.tool("search_catalog", query=words)["items"][0]["dataset"] == "sales"
        assert [d["id"] for d in shared.call("GET", f"/published-datasets?q={words}", actor="reader")] == [
            "sales"
        ]
    (measure,) = shared.tool("search_catalog", query="turnover")["items"][0]["matching_measures"]
    assert measure["name"] == "revenue"


# Renaming a column, reviewing a merge


def test_a_rename_updates_the_definitions_that_name_the_column(sales):
    """Measures, the relationship on both sides, the grain and the default date."""
    client = {"measures": [{"name": "clients", "formula": 'COUNT(DISTINCT "Customer_ID")'}]}
    entry = {**SEMANTICS["sales:result"], "grain": ["order_id", "customer_id"]}
    row = "1 AS order_id, 'c1' AS customer_id, 9 AS revenue, 4 AS margin, DATE '2026-07-01' AS order_date"
    buyer = "-- @output result\nSELECT 'c1' AS customer_id, 'Retail' AS segment, 'Lyon' AS city;\n"
    sales.save(
        {"templates/sales.sql": f"-- @output result\nSELECT {row};\n", "templates/customers.sql": buyer}
    )
    query = {"measures": ["margin_rate"], "group_by": ["customer_id"]}
    entry["questions"] = [{"question": "Margin rate by customer?", "query": query}]
    sales.save({"semantics.json": dumps({"sales:result": entry, "customers:result": client})})

    def rename(node, column, name):
        lineage = f"/worktrees/{sales.main}/lineage"
        target = {"environment": "dev", "node": node, "port": "result", "column": column, "name": name}
        plan = sales.call("GET", f"{lineage}/impact?{urlencode(target)}", actor="editor")
        assert not plan["manual"], plan["manual"]
        applied = {**target, "revision": plan["revision"], "token": plan["token"]}
        sales.call("POST", f"{lineage}/rename", applied, "editor")
        return plan, json.loads(sales.projects.snapshot(sales.main)["files"]["semantics.json"])

    plan, saved = rename("sales", "revenue", "amount")
    assert [m["formula"] for m in saved["sales:result"]["measures"]] == [
        "SUM(amount)",
        "SUM(margin) / SUM(amount)",
        "COUNT(*)",
    ]
    edits = [e for e in plan["edit"] if e["file"] == "semantics.json"]
    assert [(e["definition"], e["label"], e["excerpt"], e["after"]) for e in edits] == [
        ("measure", "revenue", "SUM(revenue)", "SUM(amount)"),
        ("measure", "margin_rate", "SUM(margin) / SUM(revenue)", "SUM(margin) / SUM(amount)"),
    ]
    plan, saved = rename("sales", "customer_id", "buyer")
    assert saved["sales:result"]["questions"][0]["query"]["group_by"] == ["buyer"]
    assert [
        (e["label"], e["excerpt"], e["after"]) for e in plan["edit"] if e.get("definition") == "question"
    ] == [("Margin rate by customer?", "customer_id", "buyer")]
    assert saved["sales:result"]["relationships"][0]["columns"] == {"buyer": "customer_id"}
    assert saved["sales:result"]["grain"] == ["order_id", "buyer"]
    _, saved = rename("customers", "customer_id", "id")
    assert saved["sales:result"]["relationships"][0]["columns"] == {"buyer": "id"}
    assert saved["customers:result"]["measures"][0]["formula"] == 'COUNT(DISTINCT "id")'
    _, saved = rename("sales", "order_date", "day")
    assert saved["sales:result"]["date"] == "day"


def test_the_review_of_a_merge_reminds_of_what_readers_would_miss(sales):
    engine, main = sales.engine, sales.main
    files = sales.projects.snapshot(main)["files"]

    def reminders(worktree=main, **changes):
        proposed = {**files, **changes}
        return schema_impact.review_impact(engine, worktree, "prod", files, proposed)["datasets"]

    calculation = SALES.replace("i * 7 % 90", "i * 9 % 90")
    (reminder,) = reminders(**{"templates/sales.sql": calculation})
    assert reminder == {
        "id": "sales",
        "name": "Order margin",
        "node": "sales",
        "port": "result",
        "removed": False,
        "outdated": True,
        "broken": [],
        "new_columns": [],
    }
    # Rewording a measure in the same merge is what the reminder asks for.
    reworded = json.loads(files["semantics.json"])
    reworded["sales:result"]["measures"][0]["description"] = "Billed amount, after discounts"
    assert not reminders(**{"templates/sales.sql": calculation, "semantics.json": dumps(reworded)})
    # A column renamed by hand breaks the measure, and its new name stays out of the catalog.
    (reminder,) = reminders(**{"templates/sales.sql": SALES.replace("AS margin", "AS profit")})
    assert reminder["broken"] == [{"kind": "measure", "name": "margin_rate", "column": "margin"}]
    assert reminder["new_columns"] == ["profit"]
    # A table function gives no types without a run: the SQL still names its columns.
    unread = SALES.replace("AS margin", "AS profit").replace("FROM ", "FROM range(1), ", 1)
    (reminder,) = reminders(**{"templates/sales.sql": unread})
    assert reminder["broken"] == [{"kind": "measure", "name": "margin_rate", "column": "margin"}]
    assert reminder["new_columns"] == ["profit"]
    # A new label changes nothing that readers get, and another branch publishes nothing.
    assert not reminders(
        **{"templates/sales.sql": SALES.replace("@label Order margin", "@label Margin of orders")}
    )
    branch = sales.projects.branch(main, "feature")
    assert not reminders(branch["id"], **{"templates/sales.sql": calculation})


@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("SELECT a, b AS c, count(*) AS \"Big N\" FROM read_csv('x')", ["a", "c", "Big N"]),
        ("SELECT a FROM t UNION ALL SELECT b FROM t", ["a"]),
        ("SELECT * FROM t", []),
        ("SELECT a, s.* FROM t", []),
        ("SELECT a, count(*) FROM t", []),
        ("SELECT a, COLUMNS('b') AS b FROM t", []),
        ("SELECT a, unnest(s, recursive := true) FROM t", []),
        ("SELECT a FROM t UNION ALL BY NAME SELECT b FROM t", []),
    ],
)
def test_a_query_names_its_columns_only_when_it_writes_them_all(sql, names):
    assert projection_names(query_tree(sql)) == names


# Suggestions


def test_the_flow_suggests_measures_a_relationship_and_the_grain(sales):
    sales.save({"semantics.json": "{}"})
    found = sales.editor()
    suggested = found["suggestions"]
    assert [(m["name"], m["formula"]) for m in suggested["measures"]] == [
        ("revenue", "SUM(revenue)"),
        ("margin", "SUM(margin)"),
        ("orders", "COUNT(*)"),
        ("margin_rate", "SUM(margin) / SUM(revenue)"),
    ]
    assert suggested["measures"][0]["node_name"][0]["label"] == "Margin by segment"
    assert suggested["grain"]["columns"] == ["order_id"] and suggested["grain"]["passed"]
    # A dismissed suggestion never comes back, however its formula is written.
    sales.save(
        {
            "semantics.json": dumps(
                {
                    "sales:result": {
                        "measures": [{"name": "turnover", "formula": "sum( Revenue )"}],
                        "dismissed": ["measure count( * )", suggested["grain"]["key"]],
                    }
                }
            )
        }
    )
    found = sales.editor()
    assert [m["name"] for m in found["suggestions"]["measures"]] == ["margin", "margin_rate"]
    assert found["suggestions"]["grain"] is None and found["tested"]["columns"] == ["order_id"]
    assert [(item["node"], item["measures"]) for item in found["computed"]] == [("by_segment", ["turnover"])]


def test_an_aggregate_after_a_join_computes_a_measure_alike_when_no_row_is_repeated(sales):
    nodes = [{"id": name, "template": name, "params": {}} for name in ("sales", "customers", "by_segment")]
    edges = [edge("sales", "by_segment", "sales"), edge("customers", "by_segment", "customers")]

    def alike(join, **definitions):
        template = f"""-- @label Margin by segment
-- @input sales
-- @input customers
-- @output result
SELECT c.segment, SUM(s.margin) AS margin FROM {{{{ sales }}}} s
{join} {{{{ customers }}}} c ON s.customer_id = c.customer_id GROUP BY c.segment;
"""
        entry = {"measures": [{"name": "margin", "formula": "SUM(margin)"}], **definitions}
        sales.save(
            {
                "flow.json": flow(sales.project, *nodes, edges=edges),
                "templates/by_segment.sql": template,
                "semantics.json": dumps({"sales:result": entry}),
            }
        )
        return [(item["node"], item["measures"]) for item in sales.editor()["computed"]]

    declared = SEMANTICS["sales:result"]["relationships"]
    assert alike("LEFT JOIN", relationships=declared) == [("by_segment", ["margin"])]
    # Without the relationship, nothing tells that customers never repeat a sale.
    assert alike("LEFT JOIN") == []
    assert alike("JOIN", relationships=declared) == []


def test_the_publish_dialog_tells_what_the_flow_suggests(sales):
    sales.save({"semantics.json": "{}"})
    path = f"/worktrees/{sales.main}/publication?node="
    offered = sales.call("GET", path + "sales", actor="editor")["semantics"]
    assert (offered["measures"], offered["suggested"]) == (0, 4)
    assert [(item["node"], item["name"][0]["label"]) for item in offered["nodes"]] == [
        ("by_segment", "Margin by segment")
    ]
    assert sales.call("GET", path + "visits", actor="editor")["semantics"]["suggested"] == 0


def test_northstar_suggests_through_its_components(tmp_path):
    """Orders joined to customers and fees, then summed up by a component inside another one."""
    app = create_app(tmp_path / "instance", watch=False, schedule=False)
    with TestClient(app) as client:
        engine, store = app.state.services.engine, app.state.services.store
        user = app.state.auth.public(store.find_user("admin"))
        secret = app.state.auth.login("admin", app.state.auth.initial_password)
        created = client.post("/api/example", headers={"cookie": f"duckpad_session={secret}"})
        assert created.is_success, created.text
        tree = created.json()
        assert join_run(store, engine.launch(tree["id"], "dev")["id"])["status"] == "success"
        columns = engine.column_lineage.analysis(tree["id"], "dev")[0]
        for identity, node in (("orders", "net"), ("customers", "customers"), ("fees", "fees")):
            shown = [column["name"] for column in columns[node, "result"]["columns"]]
            data = type("Data", (), {"id": identity, "node": node, "port": "result", "hidden": []})
            data.shown, data.name = shown, identity.title()
            data.access, data.description = "members", None
            engine.published_datasets.publish(user, tree["project"], data)
        found = engine.semantics.editor(user, tree["id"], "net", "result")["suggestions"]
        assert {m["name"]: m["formula"] for m in found["measures"]} == {
            "revenue": "SUM(amount)",
            "average_order": "AVG(amount)",
            "smallest_order": "MIN(amount)",
            "largest_order": "MAX(amount)",
            "orders": "COUNT(*)",
            "customers": "COUNT(DISTINCT customer_id)",
            "net_revenue": "SUM(net_amount)",
        }
        assert [part["label"] for part in found["measures"][0]["node_name"]][-1] == "Revenue by region"
        assert {r["dataset"]: r["columns"] for r in found["relationships"]} == {
            "customers": {"customer_id": "customer_id"},
            "fees": {"channel": "channel"},
        }
        # The component keeps some orders only: its figures are not those of the whole dataset.
        revenue = {"net:result": {"measures": [{"name": "revenue", "formula": "SUM(amount)"}]}}
        snapshot = engine.projects.snapshot(tree["id"])
        files = {**snapshot["files"], "semantics.json": dumps(revenue)}
        engine.projects.write(tree["id"], snapshot["revision"], files)
        assert engine.semantics.editor(user, tree["id"], "net", "result")["computed"] == []
        # Customers are the other side of the join: nothing there is one row per customer.
        assert engine.semantics.editor(user, tree["id"], "customers", "result")["suggestions"] == {
            "measures": [],
            "relationships": [],
            "grain": None,
        }


def test_formulas_compare_whatever_their_spelling():
    assert canonical("sum( A )/ count( * )") == canonical('SUM("a") / COUNT(*)')
    assert measure_key("COUNT(*)") == "measure COUNT(*)"


# Files: merges, components, copies


def side(**entry):
    return {"flow.json": "{}", "semantics.json": dumps({"a:result": entry})}


def measure(name, formula, **fields):
    return {"name": name, "formula": formula, **fields}


def test_branches_that_change_different_measures_lose_nothing():
    base = side(measures=[measure("x", "SUM(a)"), measure("y", "SUM(b)")], synonyms=["one"], notes="n")
    current = side(measures=[measure("x", "SUM(a) * 2"), measure("y", "SUM(b)")], synonyms=["one", "two"])
    proposal = side(
        measures=[measure("x", "SUM(a)"), measure("y", "SUM(b)", format="EUR"), measure("z", "COUNT(*)")],
        synonyms=["three"],
        notes="n",
        grain=["a"],
    )
    merged, conflicts = merge_files(base, current, proposal)
    assert not conflicts
    assert json.loads(merged["semantics.json"]) == {
        "a:result": {
            "measures": [
                measure("x", "SUM(a) * 2"),
                measure("y", "SUM(b)", format="EUR"),
                measure("z", "COUNT(*)"),
            ],
            "synonyms": ["two", "three"],
            "grain": ["a"],
        }
    }
    # Two branches that both write the first measures of an output.
    merged, conflicts = merge_files(
        {"flow.json": "{}"}, side(measures=[measure("x", "SUM(a)")]), side(measures=[measure("y", "SUM(b)")])
    )
    assert not conflicts and len(json.loads(merged["semantics.json"])["a:result"]["measures"]) == 2


def test_the_same_measure_on_both_branches_is_one_conflict():
    """A formula and the meaning of another one never merge into a third measure."""
    base = side(measures=[measure("rate", "SUM(a) / SUM(b)", description="Before tax")])
    current = side(measures=[measure("rate", "SUM(a) / SUM(c)", description="Before tax")])
    proposal = side(measures=[measure("rate", "SUM(a) / SUM(b)", description="After tax")])
    _, conflicts = merge_files(base, current, proposal)
    assert conflicts == ["semantics.json/a:result/measures/rate"]
    details = conflict_details({"base": base, "current": current, "proposal": proposal, "paths": conflicts})
    (field,) = details["fields"]
    assert field["current"]["value"]["formula"] == "SUM(a) / SUM(c)"
    assert field["incoming"]["value"]["description"] == "After tax"
    chosen, left = merge_files(base, current, proposal, choices={conflicts[0]: "incoming"}, evidence=[])
    assert not left and "After tax" in chosen["semantics.json"] and "SUM(c)" not in chosen["semantics.json"]


def component_bundle():
    """A component that computes sales, used once and published by its instance."""
    component = {
        "id": "sales",
        "name": "Sales",
        "nodes": [{"id": "rows", "template": "rows", "params": {}}],
        "edges": [],
        "outputs": {"report": {"node": "rows", "port": "result"}},
    }
    return files_to_bundle(
        {
            "flow.json": flow("p", {"id": "one", "component": "sales", "params": {}}),
            "components/sales.json": dumps(component),
            "templates/rows.sql": "-- @label Rows\n-- @output result\nSELECT 1 AS a;\n",
            "semantics.json": dumps({"one:report": {"measures": [measure("total", "SUM(a)")]}}),
        }
    )


def test_an_imported_component_keeps_its_definitions():
    source = component_bundle()
    destination = files_to_bundle({"flow.json": flow("q")})
    result, identity = import_definition(destination, source, "components", "sales", {"project": "p"})
    assert result["components"][identity]["semantics"] == {
        "rows:result": {"measures": [measure("total", "SUM(a)")]}
    }
    assert not semantics.problems(result)
    before = files_to_bundle(bundle_to_files(result))
    result["flow"]["nodes"].append({"id": "copy", "component": identity, "params": {}})
    reconcile_documentation(before, result)
    # The output of the new instance finds the definitions of the node that computes it.
    key, entry = semantics.defined(result, "copy", "report")
    assert key == "copy::rows:result" and entry["measures"][0]["name"] == "total"
    # Deleting the instance deletes them.
    after = files_to_bundle(bundle_to_files(result))
    after["flow"]["nodes"] = []
    reconcile_documentation(result, after)
    assert not after["semantics"]


def test_grouping_nodes_moves_their_definitions():
    bundle = files_to_bundle(
        {
            "flow.json": flow("p", {"id": "rows", "template": "rows", "params": {}}),
            "templates/rows.sql": "-- @label Rows\n-- @output result\nSELECT 1 AS a;\n",
            "semantics.json": dumps({"rows:result": {"notes": "Kept"}}),
        }
    )
    grouped, instance = group(bundle, ["rows"], "Rows")
    assert grouped["semantics"] == {f"{instance}::rows:result": {"notes": "Kept"}}


def test_an_exported_and_a_copied_project_keep_their_definitions(shared):
    headers = shared.headers["owner"]
    archive = shared.client.get(f"/api/worktrees/{shared.main}/archive.zip", headers=headers)
    assert archive.status_code == 200, archive.text
    imported = shared.client.post(
        "/api/projects/import",
        headers=headers,
        files={"file": ("margin.zip", archive.content, "application/zip")},
        data={"name": "Margin copy"},
    )
    assert imported.is_success, imported.text
    tree = imported.json()
    assert json.loads(shared.projects.snapshot(tree["id"])["files"]["semantics.json"]) == SEMANTICS


def test_the_limits_of_a_formula_are_those_of_the_parser():
    assert len(measures.references("(" * 900 + "SUM(a)" + ")" * 900)) == 1
    with pytest.raises(Problem, match="at most"):
        measures.references("SUM(a)" + " + 1" * 1000)
