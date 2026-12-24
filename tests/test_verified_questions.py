"""Questions whose answer someone checked: saving, replaying, showing them, and trying new ones."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from test_mcp import served
from test_semantics import SEMANTICS, side
from test_semantics import sales as sales

from duckpad import schema_impact, semantics
from duckpad.assistant.catalog import describe_dataset, search_catalog
from duckpad.assistant.tools import Dependencies
from duckpad.catalog_sql import timed_out
from duckpad.comparison import compare_files
from duckpad.merge import merge_files
from duckpad.util import Problem, dumps
from duckpad.verified_questions import normalized, same_answer

QUESTION = "What was the margin rate by segment in Q3?"
QUERY = {
    "measures": ["margin_rate", "orders"],
    "group_by": ["customers.segment"],
    "period": {"start": "2026-07-01", "end": "2026-09-30"},
    "order": [["margin_rate", "desc"]],
}
COUNT = {"sql": "SELECT count(*) AS orders FROM sales"}


class Asked:
    """Calls that verify questions on the sales, and what each account gets of them."""

    def __init__(self, sales):
        self.sales, self.questions = sales, sales.engine.questions

    def compute(self, query, actor="editor"):
        user = self.sales.accounts[actor]
        return self.questions.compute(user, "sales", normalized(query))

    def send(self, question=QUESTION, query=QUERY, actor="editor", answer=None, dataset="sales", **options):
        answer = answer or self.compute(query)
        seen = {
            "columns": [column["name"] for column in answer["columns"]],
            "rows": answer["rows"],
            "truncated": answer["truncated"],
        }
        data = {"question": question, "query": query, "answer": seen, **options}
        return self.sales.request("POST", f"/published-datasets/{dataset}/questions", data, actor)

    def verify(self, *args, **options):
        response = self.send(*args, **options)
        assert response.status_code == 200, response.text
        return response.json()

    def all(self, actor="editor"):
        """The questions of the dataset page, once those that wait were checked."""
        end = time.monotonic() + 20
        while time.monotonic() < end:
            found = self.sales.view(actor, "sales")["questions"]
            if all(question["state"] != "waiting" for question in found):
                return found
            time.sleep(0.05)
        raise AssertionError(found)

    def one(self, actor="editor"):
        [question] = self.all(actor)
        return question

    def file(self, worktree=None):
        files = self.sales.projects.snapshot(worktree or self.sales.main)["files"]
        return json.loads(files["semantics.json"])["sales:result"]

    def examples(self):
        return self.sales.tool("describe_dataset", dataset="sales")["verified_questions"]

    def change_data(self, amount="(30 + i * 3 % 25)"):
        text = self.sales.templates["sales"].replace("(20 + i * 3 % 25)", amount)
        self.sales.save({"templates/sales.sql": text})
        self.sales.run()


@pytest.fixture
def asked(sales):
    return Asked(sales)


# Saving


def test_a_question_is_saved_with_its_query_and_its_answer_stays_out_of_git(asked):
    saved = asked.verify(closed=True)
    assert not saved["waits"]
    [entry] = asked.file()["questions"]
    assert entry.pop("verified")
    assert entry == {
        "question": QUESTION,
        "query": QUERY,
        "formulas": {"margin_rate": "SUM(margin) / SUM(revenue)", "orders": "COUNT(*)"},
        "author": "editor",
        "closed": True,
    }
    # The other definitions of the dataset stay as they were.
    assert {k: v for k, v in asked.file().items() if k != "questions"} == SEMANTICS["sales:result"]
    rate = asked.compute(QUERY)["rows"][0][1]
    history = asked.sales.projects.git(
        asked.sales.projects.get(asked.sales.main)["path"], "log", "-p", "--all", "--", "semantics.json"
    )
    assert QUESTION in history
    assert str(rate) not in history
    question = asked.one()
    assert (question["state"], question["author"], question["offered"]) == ("same", "editor", True)


def test_agents_get_verified_questions_as_examples_that_run_as_they_are(asked):
    asked.verify()
    asked.verify("How many orders are there?", COUNT)
    first, second = asked.examples()
    assert first["question"] == QUESTION
    assert first["query"] == {"dataset": "sales", **QUERY}
    assert asked.sales.tool("query_catalog", **first["query"])["rows"] == asked.compute(QUERY)["rows"]
    assert second["query"] == COUNT
    [hit, *_] = asked.sales.tool("search_catalog", query="how many orders, and their margin")["items"]
    assert [q["question"] for q in hit["verified_questions"]] == ["How many orders are there?", QUESTION]
    [hit, *_] = asked.sales.tool("search_catalog", query="turnover")["items"]
    assert (hit["dataset"], hit.get("verified_questions")) == ("sales", None)
    # SQL is no example for agents that cannot write any.
    asked.sales.engine.agent_catalog.configure(False)
    assert [q["question"] for q in asked.examples()] == [QUESTION]


def test_a_reader_outside_the_project_asks_but_never_saves(asked):
    asked.verify(closed=True)
    assert asked.sales.change("owner", "sales", access="everyone").is_success
    assert asked.sales.change("owner", "customers", access="everyone").is_success
    question = asked.one("outsider")
    assert (question["question"], question["author"]) == (QUESTION, "")
    path = "/published-datasets/sales/question?text=" + QUESTION.replace("?", "%3F")
    answer = asked.sales.call("GET", path, actor="outsider")
    assert answer["answer"]["rows"] == asked.compute(QUERY)["rows"]
    # Who verified it, and the values of older data, stay with the members of the project.
    assert answer["reference"] is None and "same" not in answer
    assert asked.sales.call("GET", path, actor="reader")["reference"]["by"] == "editor"
    for actor in ("outsider", "reader", "operator"):
        assert asked.send("Another question?", actor=actor).status_code == 403
    assert len(asked.file()["questions"]) == 1


def test_what_is_verified_is_what_the_instance_computes(asked):
    answer = asked.compute(QUERY)
    asked.change_data()
    refused = asked.send(answer=answer)
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "question_answer_changed"
    assert detail["answer"]["rows"] == asked.compute(QUERY)["rows"]
    assert "questions" not in asked.file()
    asked.verify(answer=detail["answer"])


def test_saving_a_question_resolves_no_dependency(asked, monkeypatch):
    """The repository is locked meanwhile, and a resolution can take minutes."""

    def refuse(*args):
        raise AssertionError("dependencies were resolved")

    monkeypatch.setattr(asked.sales.projects, "_locked_dependencies", refuse)
    asked.verify()


def test_a_question_is_verified_once_and_can_be_corrected(asked):
    asked.verify()
    repeated = asked.send(QUESTION.upper())
    assert repeated.json()["detail"]["code"] == "question_exists"
    asked.verify("How many orders?", COUNT, replaces=QUESTION)
    [entry] = asked.file()["questions"]
    assert (entry["question"], entry["query"]) == ("How many orders?", COUNT)
    assert "formulas" not in entry


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ({"sql": "SELECT count(*) AS visits FROM visits"}, "question_other_dataset"),
        ({"measures": ["profit"]}, "unknown_measure"),
        ({"sql": "SELECT * FROM read_csv('/etc/passwd')"}, "sql_refused"),
    ],
)
def test_a_query_that_the_dataset_does_not_answer_is_refused(asked, query, code):
    response = asked.send(query=query, answer={"columns": [], "rows": [], "truncated": False})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    assert "questions" not in asked.file()


# Replaying


def test_an_update_tells_whether_a_closed_period_changed(asked):
    asked.verify(closed=True)
    asked.verify("How is the margin rate now?", {"measures": ["margin_rate"]})
    asked.sales.run()
    assert [q["state"] for q in asked.all()] == ["same", "runs"]
    asked.change_data()
    assert [(q["state"], q["offered"]) for q in asked.all()] == [("changed", False), ("runs", True)]
    # Agents get no example that someone still has to look at.
    assert [q["question"] for q in asked.examples()] == ["How is the margin rate now?"]
    path = "/published-datasets/sales/question?text=" + QUESTION.replace("?", "%3F")
    shown = asked.sales.call("GET", path, actor="editor")
    assert not shown["same"]
    assert shown["reference"]["rows"] != shown["answer"]["rows"]
    asked.verify(closed=True, replaces=QUESTION, answer=shown["answer"])
    assert [q["state"] for q in asked.all()] == ["same", "runs"]


def test_the_checks_neither_slow_a_run_down_nor_call_a_model(asked, monkeypatch):
    asked.verify(closed=True)
    catalog, started, resume = asked.sales.engine.agent_catalog, threading.Event(), threading.Event()
    run = catalog.run

    def slow(*args):
        started.set()
        assert resume.wait(20)
        return run(*args)

    def refuse(*args, **kwargs):
        raise AssertionError("a check calls no model")

    monkeypatch.setattr(catalog, "run", slow)
    monkeypatch.setattr(asked.sales.app.state.assistant.configuration, "model", refuse)
    asked.change_data()
    # The run is over and readers have its data, while the check still waits.
    assert started.wait(20)
    assert asked.sales.view("reader", "sales")["questions"][0]["state"] == "waiting"
    resume.set()
    assert asked.one()["state"] == "changed"


@pytest.mark.parametrize(("slow", "state"), [(1, "same"), (2, "failed")])
def test_a_query_that_a_busy_server_stopped_is_tried_once_more(asked, monkeypatch, slow, state):
    asked.verify(query={"measures": ["margin_rate"]}, closed=True)
    catalog, runs = asked.sales.engine.agent_catalog, []
    run = catalog.run

    def busy(*args):
        runs.append(args)
        if len(runs) <= slow:
            raise timed_out()
        return run(*args)

    monkeypatch.setattr("duckpad.verified_questions.RETRY", 0.05)
    monkeypatch.setattr(catalog, "run", busy)
    # The same values, computed again.
    asked.change_data("(20 + i * 3 % 25 + 0)")
    assert asked.one()["state"] == state
    assert len(runs) == 2


def test_an_instance_that_stops_does_not_wait_for_a_check(asked, monkeypatch):
    asked.verify()
    engine, started = asked.sales.engine, threading.Event()
    held = threading.BoundedSemaphore(1)
    held.acquire()
    monkeypatch.setattr(engine.agent_catalog.queries, "slots", held)
    monkeypatch.setattr("duckpad.catalog_sql.QUEUE_WAIT", 0.05)
    keep = engine.questions._computed

    def computed(*args):
        started.set()
        return keep(*args)

    monkeypatch.setattr(engine.questions, "_computed", computed)
    asked.change_data()
    assert started.wait(20)
    before = time.monotonic()
    engine.questions.close()
    assert time.monotonic() - before < 3


def test_a_changed_or_deleted_measure_marks_its_questions(asked):
    asked.verify(closed=True)
    asked.verify("How many orders?", {"measures": ["orders"]})
    measures = SEMANTICS["sales:result"]["measures"]
    questions = asked.file()["questions"]

    def states(kept, worktree=None):
        asked.sales.define(worktree, measures=kept, questions=questions)
        return [(q["state"], q["measure"]) for q in asked.sales.editor(worktree=worktree)["questions"]]

    spelled = [{**m, "formula": m["formula"].lower().replace("(", "( ")} for m in measures]
    assert states(spelled) == [("same", ""), ("runs", "")]
    changed = [
        {**m, "formula": "SUM(margin) / COUNT(*)"} if m["name"] == "margin_rate" else m for m in measures
    ]
    assert states(changed) == [("measure_changed", "margin_rate"), ("runs", "")]
    assert [q["question"] for q in asked.examples()] == ["How many orders?"]
    branch = asked.sales.projects.branch(asked.sales.main, "clean")["id"]
    assert states(measures[:2], branch) == [("measure_missing", "orders")] * 2
    warnings = [
        d["message"]
        for d in asked.sales.projects.snapshot(branch)["diagnostics"]
        + asked.sales.engine.semantics.warnings(
            asked.sales.accounts["editor"], asked.sales.projects.snapshot(branch)
        )
        if d.get("code") == "semantics"
    ]
    assert warnings == [
        f"Verified question “{text}” of Order margin uses the measure orders, which is no longer defined"
        for text in (QUESTION, "How many orders?")
    ]
    # Verifying the answer again takes the formula of today.
    asked.verify(closed=True, replaces=QUESTION)
    assert [q["state"] for q in asked.all()] == ["same", "runs"]


def test_a_question_that_no_longer_runs_says_why(asked):
    asked.verify("Which orders?", {"sql": "SELECT order_id, margin FROM sales ORDER BY 1"}, closed=True)
    shown = ["order_id", "customer_id", "revenue", "order_date"]
    changed = asked.sales.change("editor", "sales", shown=shown, hidden=["email", "margin"])
    assert changed.is_success, changed.text
    question = asked.one()
    assert question["state"] == "failed"
    assert "margin" in question["error"]
    # No stored answer keeps a value of the excluded column.
    [state] = asked.sales.store.verified_answers("sales").values()
    assert state["status"] == "failed"
    [key] = asked.sales.store.verified_answers("sales")
    assert asked.sales.store.verified_reference("sales", key) is None
    # The error names a column that only the members of the project may know about.
    assert asked.sales.change("owner", "sales", access="everyone").is_success
    assert asked.all("outsider") == []


def test_a_question_on_a_dataset_out_of_reach_tells_nothing_about_it(asked):
    asked.sales.save(
        {
            "semantics.json": dumps(
                {
                    "sales:result": {
                        **SEMANTICS["sales:result"],
                        "questions": [
                            {"question": "Closed?", "query": {"sql": "SELECT secret FROM hidden_dataset"}},
                            {"question": "Missing?", "query": {"sql": "SELECT secret FROM no_dataset"}},
                        ],
                    }
                }
            )
        }
    )
    assert [(q["state"], q["error"]) for q in asked.all()] == [("dataset", None)] * 2
    assert asked.examples() == []


def test_a_dataset_that_is_unpublished_leaves_no_answer(asked):
    asked.verify(closed=True)
    [state] = asked.sales.store.verified_answers("sales").values()
    assert state["read"]["customers"] == ["customer_id", "segment"]
    asked.sales.call("DELETE", "/published-datasets/customers", actor="editor")
    assert asked.sales.store.verified_answers() == {}
    assert asked.one()["state"] == "dataset"
    asked.verify("How many orders?", COUNT)
    asked.sales.call("DELETE", "/published-datasets/sales", actor="editor")
    assert asked.sales.store.verified_answers() == {}


def test_definitions_that_arrive_without_data_are_checked_when_someone_looks(asked):
    asked.sales.define(questions=[{"question": QUESTION, "query": QUERY, "closed": True}])
    question = asked.one()
    # Verified elsewhere: it runs, and this instance has nothing to compare it with.
    assert (question["state"], question["offered"]) == ("new", True)
    asked.verify(closed=True, replaces=QUESTION)
    assert asked.one()["state"] == "same"
    # An answer whose question is gone goes away with the next check.
    asked.sales.define(questions=[{"question": "How many?", "query": COUNT}])
    assert asked.one()["state"] == "runs"
    end = time.monotonic() + 10
    while len(asked.sales.store.verified_answers("sales")) > 1 and time.monotonic() < end:
        time.sleep(0.05)
    assert len(asked.sales.store.verified_answers("sales")) == 1


def test_answers_compare_whatever_the_order_and_the_last_digits():
    def answer(*rows, truncated=False):
        return {"columns": ["a", "b"], "rows": [list(row) for row in rows], "truncated": truncated}

    first = answer(("x", 0.1 + 0.2), ("y", 1))
    assert same_answer(first, answer(("y", 1), ("x", 0.3)))
    assert not same_answer(first, answer(("y", 1), ("x", 0.31)))
    assert not same_answer(first, answer(("x", 0.3)))
    assert not same_answer(first, answer(("x", 0.3), ("y", 1), truncated=True))
    assert not same_answer(answer(("x", True)), answer(("x", 1)))
    assert not same_answer(answer(("x", "1.0")), answer(("x", 1.0)))


# The file


@pytest.mark.parametrize(
    ("question", "words"),
    [
        ({"query": COUNT}, "each question of sales:result"),
        ({"question": "a", "query": {}}, "the measures of the question 'a'"),
        ({"question": "a", "query": {**COUNT, "measures": ["orders"]}}, "either measures or SQL"),
        ({"question": "a", "query": {"measures": ["a"], "filters": ["b"]}}, "must name a column"),
        ({"question": "a", "query": {"measures": ["a"], "order": [["a", "up"]]}}, '"asc" or "desc"'),
        ({"question": "a", "query": {"measures": ["a"], "limit": True}}, "from 1 to 500"),
        ({"question": "a", "query": COUNT, "verified": "yesterday"}, "2026-01-31"),
        ({"question": "a", "query": COUNT, "closed": "yes"}, "true or false"),
        ({"question": "a", "query": COUNT, "formulas": ["b"]}, "formulas"),
    ],
)
def test_an_invalid_question_is_explained(question, words):
    with pytest.raises(Problem, match=words.replace("[", r"\[")):
        semantics.declarations({"semantics": {"sales:result": {"questions": [question]}}})


def question(text, query=COUNT, **fields):
    return {"question": text, "query": query, **fields}


def test_branches_that_verify_different_questions_lose_nothing():
    base = side(questions=[question("a"), question("b")])
    ours = side(questions=[question("a", closed=True), question("b"), question("c")])
    theirs = side(questions=[question("b", {"measures": ["orders"]}), question("d")])
    merged, conflicts = merge_files(base, ours, theirs)
    # "a" changed here and was removed there: someone has to choose.
    assert conflicts == ["semantics.json/a:result/questions/a"]
    theirs = side(questions=[question("a"), question("b", {"measures": ["orders"]}), question("d")])
    merged, conflicts = merge_files(base, ours, theirs)
    assert not conflicts
    assert json.loads(merged["semantics.json"])["a:result"]["questions"] == [
        question("a", closed=True),
        question("b", {"measures": ["orders"]}),
        question("c"),
        question("d"),
    ]


def test_a_query_never_mixes_what_two_branches_verified():
    def version(**query):
        return side(questions=[question("a", {"measures": ["orders"], **query})])

    _, conflicts = merge_files(
        version(), version(group_by=["region"]), version(filters=[{"column": "region", "value": "North"}])
    )
    assert conflicts == ["semantics.json/a:result/questions/a"]


def test_a_comparison_lists_each_question(asked):
    before = asked.sales.projects.snapshot(asked.sales.main)["files"]
    asked.verify("Margin in A/B segments?")
    after = asked.sales.projects.snapshot(asked.sales.main)["files"]
    changes = compare_files(before, after)["entities"]
    [change] = [change for change in changes if change["status"] != "unchanged"]
    assert (change["kind"], change["status"]) == ("question", "added")
    assert change["id"] == "question/sales:result/Margin in A/B segments?"


def test_a_merge_reminds_of_the_questions_that_lose_a_column(asked):
    sales = asked.sales
    query = {
        "measures": ["orders"],
        "group_by": ["order_date:month", "customer.segment"],
        "period": {"column": "order_date", "start": "2026-07-01"},
    }
    entry = asked.file() | {"questions": [{"question": QUESTION, "query": query}]}
    files = sales.projects.snapshot(sales.main)["files"] | {"semantics.json": dumps({"sales:result": entry})}
    text = files["templates/sales.sql"].replace("order_date", "ordered_on")
    # The grain and the default date go with it; the column of another dataset is not this output's.
    [reminder] = schema_impact.review_impact(
        sales.engine, sales.main, "prod", files, files | {"templates/sales.sql": text}
    )["datasets"]
    assert {"kind": "question", "name": QUESTION, "column": "order_date"} in reminder["broken"]


def test_a_rename_follows_the_columns_that_a_question_names():
    from duckpad.column_impact import renamed_query

    query = {
        "measures": ["orders", "region"],
        "group_by": ["Region", "day:month", "customers.region"],
        "filters": [{"column": "region", "op": "in", "value": ["region"]}],
        "period": {"column": "day", "start": "2026-01-01"},
        "order": [["region", "asc"], ["day:month", "desc"]],
    }
    renamed = renamed_query(query, {"region"}, {"customers": set()}, "area")
    assert renamed["group_by"] == ["area", "day:month", "customers.region"]
    assert renamed["filters"] == [{"column": "area", "op": "in", "value": ["region"]}]
    # A measure keeps its name in the order.
    assert (renamed["order"], renamed["measures"]) == (query["order"], query["measures"])
    renamed = renamed_query(query, {"day"}, {"customers": {"region"}}, "area")
    assert renamed["group_by"] == ["Region", "area:month", "customers.area"]
    assert renamed["period"] == {"column": "area", "start": "2026-01-01"}
    assert renamed["order"] == [["region", "asc"], ["area:month", "desc"]]


# Trying a question


class Model:
    """A model that calls tools in order, then answers; it records what it was given."""

    def __init__(self, *calls, text="The margin rate was 24%."):
        self.calls, self.text, self.seen = calls, text, []

    async def stream(self, messages, info):
        self.seen.append(info)
        done = sum(isinstance(part, ToolReturnPart) for message in messages for part in message.parts)
        if done < len(self.calls):
            name, arguments = self.calls[done]
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(arguments), tool_call_id=f"c{done}")}
        else:
            yield self.text

    def install(self, sales):
        def reply(messages, info):
            return ModelResponse(parts=[TextPart(self.text)])

        sales.app.state.assistant.configuration.model_override = FunctionModel(
            reply, stream_function=self.stream
        )
        return self


def configure(sales, **changes):
    settings = {
        "enabled": True,
        "allow_data": True,
        "max_rows": 50,
        "providers": [{"id": "local", "kind": "ollama", "base_url": "http://localhost:1", "models": ["m"]}],
        "default_provider": "local",
        "default_model": "m",
        **changes,
    }
    secret = sales.app.state.auth.login("admin", sales.app.state.auth.initial_password)
    sales.headers["admin"] = {"cookie": f"duckpad_session={secret}"}
    response = sales.request("PUT", "/assistant/settings", settings, "admin")
    assert response.is_success, response.text


def ask(sales, question=QUESTION, actor="reader"):
    response = sales.request("POST", "/assistant/question", {"question": question}, actor)
    assert response.status_code == 200, response.text
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]["type"] == "done"
    return events[:-1], events[-1]


def test_a_question_is_answered_with_the_four_catalog_tools_alone(sales, asked):
    configure(sales)
    model = Model(
        ("search_catalog", {"query": "margin rate segment"}),
        ("describe_dataset", {"dataset": "sales"}),
        ("query_catalog", {"dataset": "sales", **QUERY}),
    ).install(sales)
    steps, done = ask(sales, actor="outsider")
    # The datasets are closed to this account: it learns nothing of them.
    assert done["answer"] is None
    steps, done = ask(sales)
    assert [(step["tool"], step["dataset"]) for step in steps] == [
        ("search_catalog", ""),
        ("describe_dataset", "sales"),
        ("query_catalog", "sales"),
    ]
    assert (done["status"], done["text"]) == ("complete", "The margin rate was 24%.")
    answer = done["answer"]
    assert answer["query"] == QUERY
    assert answer["rows"] == asked.compute(QUERY)["rows"]
    assert [m["name"] for m in answer["measures"]] == ["margin_rate", "orders"]
    assert answer["period"] == {"column": "order_date", "start": "2026-07-01", "end": "2026-09-30"}
    assert answer["sql_author"] == "duckpad"
    given = model.seen[-1]
    assert {tool.name for tool in given.function_tools} == {
        "search_catalog",
        "describe_dataset",
        "column_values",
        "query_catalog",
    }
    assert "start with search_catalog" in given.instructions
    assert sales.main not in given.instructions
    # What an editor verifies is this answer as it was sent.
    asked.verify(answer=answer)


def test_an_answer_by_sql_is_told_apart(sales):
    configure(sales)
    Model(("query_catalog", COUNT), text="100 orders.").install(sales)
    _, done = ask(sales)
    assert (done["answer"]["sql_author"], done["answer"]["query"]) == ("agent", COUNT)
    assert done["answer"]["rows"] == [[100]]


def test_a_question_needs_a_provider_that_may_read_data(sales):
    Model().install(sales)
    refused = sales.request("POST", "/assistant/question", {"question": QUESTION}, "reader")
    assert refused.status_code == 403
    configure(sales, allow_data=False)
    refused = sales.request("POST", "/assistant/question", {"question": QUESTION}, "reader")
    assert refused.status_code == 403


def test_an_assistant_that_may_not_read_data_gets_no_verified_question(asked):
    """Their filters hold values of the data."""
    asked.verify(
        "Margin rate of retail customers?",
        {"measures": ["margin_rate"], "filters": [{"column": "customers.segment", "value": "Retail"}]},
    )
    assert asked.one()["offered"]
    for allowed in (True, False):
        configure(asked.sales, allow_data=allowed)
        assistant = asked.sales.app.state.assistant
        token = asked.sales.headers["reader"]["cookie"].partition("=")[2]
        config = assistant.configuration
        deps = Dependencies(
            assistant.services, assistant.auth, token, config, config.get()["revision"], context={}
        )
        call = SimpleNamespace(deps=deps, tool_call_id="call")
        for found in (describe_dataset(call, "sales"), *search_catalog(call, "margin retail")["items"][:1]):
            assert found["dataset"] == "sales"
            assert bool(found.get("verified_questions")) == allowed
            assert ("Retail" in json.dumps(found)) == allowed


def test_a_question_has_the_limits_of_a_turn(sales):
    configure(sales)
    model = Model(*[("search_catalog", {"query": str(i)}) for i in range(40)]).install(sales)
    _, done = ask(sales)
    assert done["status"] == "error"
    assert "limit for this turn" in done["error"]
    assert len(model.seen) == 12


def test_asking_again_stops_the_previous_question(sales):
    configure(sales)
    started, resume = threading.Event(), threading.Event()

    async def wait(messages, info):
        import anyio

        started.set()
        while not resume.is_set():
            await anyio.sleep(0.02)
        yield "Late."

    configuration = sales.app.state.assistant.configuration
    configuration.model_override = FunctionModel(stream_function=wait)
    first = {}
    thread = threading.Thread(target=lambda: first.update(done=ask(sales)[1]))
    thread.start()
    assert started.wait(10)
    Model(text="Second.").install(sales)
    assert ask(sales)[1]["text"] == "Second."
    thread.join(10)
    resume.set()
    assert not thread.is_alive()
    assert (first["done"]["status"], first["done"]["text"]) == ("stopped", "")


def test_leaving_the_page_stops_its_question(sales):
    """Closing the response is how the page cancels: on a real connection, the model stops too."""
    configure(sales)
    started, stopped = threading.Event(), threading.Event()

    async def wait(messages, info):
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()
        yield "Late."

    sales.app.state.assistant.configuration.model_override = FunctionModel(stream_function=wait)
    with served(sales.app) as address, httpx.Client(base_url=address) as client:
        request = client.build_request(
            "POST",
            "/api/assistant/question",
            json={"question": QUESTION},
            headers={**sales.headers["reader"], "origin": address},
        )
        response = client.send(request, stream=True)
        assert response.status_code == 200 and started.wait(10)
        response.close()
        assert stopped.wait(10)
