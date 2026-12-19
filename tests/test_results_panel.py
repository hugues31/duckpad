"""Samples, column statistics, failing rows and output durations of the results panel.

None of them changes a result: they read the retained datasets on bounded cursors.
"""

import asyncio
import threading
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import duckdb
import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from helpers import join_run, wait_until

from duckpad import run_view
from duckpad.api.http import Encoded
from duckpad.app import create_app
from duckpad.bundle import bundle_to_files
from duckpad.components import group
from duckpad.execution import results, samples
from duckpad.execution.samples import Sample
from duckpad.services import Services
from duckpad.util import Problem

# Hash every input so the query stays active until its reader interrupts it.
SLOW_QUERY = "SELECT bit_xor(hash(i)) FROM range(10000000000) AS rows(i)"
ORDERS = "id,channel,amount,note\n" + "".join(
    f"{i},{['Web', 'Retail', 'Partner'][i % 3]},{i * 10},{'' if i % 4 == 0 else 'n' + str(i % 5)}\n"
    for i in range(1, 31)
)
CODE = """-- @input source
-- @output result
SELECT * FROM {{ source }};
-- @test large_amount: warning
SELECT * FROM {{ result }} WHERE amount > 250;
-- @test positive: error
SELECT * FROM {{ result }} WHERE amount <= 0;
"""


def bundle(path, code=CODE, variables=None):
    path.write_text(ORDERS)
    value = {
        "flow": {
            "name": "Results",
            "nodes": [
                {"id": "source", "template": "source", "params": {"file": str(path)}},
                {"id": "checked", "params": {}},
            ],
            "edges": [
                {
                    "id": "edge",
                    "source": "source",
                    "source_handle": "result",
                    "target": "checked",
                    "target_handle": "source",
                }
            ],
        },
        "templates": {
            "source": "-- @param file: file\n-- @output result\nSELECT * FROM read_csv({{ file }});",
        },
        "node_sql": {"nodes/checked.sql": code},
        "components": {},
        "documentation": {},
    }
    if variables is not None:
        value["variables"] = variables
    return value


@pytest.fixture
def project(services, tmp_path):
    store, projects, _, engine = services
    worktree = projects.create(
        "Results",
        bundle(
            tmp_path / "orders.csv",
            variables={"threshold": {"type": "number", "default": 100, "environments": {"prod": 200}}},
        ),
    )["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    assert run["status"] == "success", run
    return worktree


def ids(page):
    return [row["values"][0] for row in page["rows"]]


def test_result_lookup_distinguishes_nodes_ports_and_unrun_outputs(services, tmp_path):
    store, projects, _, engine = services
    flow = bundle(tmp_path / "orders.csv", CODE + "\n-- @output summary\nSELECT count(*) FROM {{ result }};")
    flow, instance = group(flow, ["source"], "Orders")
    worktree = projects.create("Results", flow)["id"]
    unrun = "No materialized result. Run this node to preview its output."
    for node, port, message in [
        ("unknown", "result", "Node not found"),
        ("checked", "typo", "Output `typo` not found on `checked`; outputs: `result`, `summary`"),
        ("checked", "summary", unrun),
        (instance, "result", f"Output `result` not found on `{instance}`; outputs: `output_1`"),
        (instance, "output_1", unrun),
    ]:
        with pytest.raises(Problem) as error:
            engine.preview(worktree, "dev", node, port)
        assert (error.value.status, str(error.value)) == (404, message)

    assert join_run(store, engine.launch(worktree, "dev")["id"])["status"] == "success"
    exposed = engine.preview(worktree, "dev", instance, "output_1")
    assert exposed["id"] == engine.preview(worktree, "dev", f"{instance}::source")["id"]


def test_sample_filters_sorts_and_searches_without_changing_the_result(services, project):
    engine = services[3]
    page = engine.preview(
        project,
        "dev",
        "checked",
        sample=Sample(filter="channel = 'Partner' AND amount > 100", order=[["amount", "desc"]]),
    )
    assert ids(page) == [29, 26, 23, 20, 17, 14, 11]
    assert page["matched_count"] == page["filtered_count"] == 7
    assert page["count"] == 30
    # Rows keep their identity in the retained result, so lineage explains them.
    assert [row["id"] for row in page["rows"]][:2] == [28, 25]
    first = engine.preview(project, "dev", "checked", sample=Sample(rows=5, order=[["amount", "desc"]]))
    assert ids(first) == [30, 29, 28, 27, 26]
    assert (first["filtered_count"], first["matched_count"]) == (5, 30)
    paged = engine.preview(project, "dev", "checked", limit=2, offset=2, sample=Sample(rows=5))
    assert ids(paged) == [3, 4]
    search = engine.preview(project, "dev", "checked", sample=Sample(search="RETAIL"))
    assert search["matched_count"] == 10
    multi = engine.preview(
        project, "dev", "checked", sample=Sample(order=[["channel", "asc"], ["amount", "desc"]])
    )
    assert ids(multi)[:3] == [29, 26, 23]


def test_a_page_returns_only_the_requested_columns(services, project):
    engine = services[3]
    sample = {"filter": "channel = 'Partner'", "search": "n1", "order": [["amount", "desc"]]}
    whole = engine.preview(project, "dev", "checked", sample=Sample(**sample))
    # The sample reads every column; the page keeps the named ones, in the order of the result.
    page = engine.preview(project, "dev", "checked", sample=Sample(**sample), only=["amount", "absent", "id"])
    assert page["columns"] == [whole["columns"][0], whole["columns"][2]]
    assert [(row["id"], row["values"]) for row in page["rows"]] == [
        (row["id"], [row["values"][0], row["values"][2]]) for row in whole["rows"]
    ]
    assert len(page["rows"]) == page["matched_count"] == whole["matched_count"] > 0
    assert page["count"] == 30
    empty = engine.preview(project, "dev", "checked", limit=2, only=[])
    assert empty["columns"] == [] and [row["values"] for row in empty["rows"]] == [[], []]


# Values of every type a search skips by its text, with the extremes DuckDB prints differently.
DOUBLES = (
    "SELECT ((hash(i) % 2000001)::DOUBLE - 1000000) / 7 * pow(10, i % 640 - 320) AS v FROM range(600) t(i) "
    "UNION ALL SELECT unnest(['inf', '-inf', 'nan', '-0.0', '5e-324', '1.7976931348623157e308', '1e21', "
    "'1e16', '0.1', '123456789012345678'])::DOUBLE UNION ALL SELECT -('nan'::DOUBLE)"
)
TIMESTAMPS = (
    "SELECT TIMESTAMP '2000-01-01' + to_microseconds((hash(i) % 20000000)::BIGINT * 1000000000 * "
    "(CASE WHEN i % 2 = 0 THEN 1 ELSE -1 END) + (hash(i) % 1000000)::BIGINT) AS v FROM range(400) t(i) "
    "UNION ALL SELECT unnest(['infinity', '-infinity', '294247-01-10 04:00:54.775806', "
    "'290309-12-22 (BC) 00:00:00', '0044-03-15 (BC) 10:00:00.5', '2026-01-01 00:00:00'])::TIMESTAMP"
)
TYPED_VALUES = {
    "BOOLEAN": "SELECT unnest([true, false, NULL]) AS v",
    **{
        name: f"SELECT TRY_CAST(v AS {name}) AS v FROM ({DOUBLES}) "
        f"UNION ALL SELECT unnest(['-{low}', '{high}', '0'])::{name}"
        for name, low, high in [
            ("TINYINT", 128, 127),
            ("SMALLINT", 32768, 32767),
            ("INTEGER", 2**31, 2**31 - 1),
            ("BIGINT", 2**63, 2**63 - 1),
            ("HUGEINT", 2**127, 2**127 - 1),
        ]
    },
    **{
        name: f"SELECT TRY_CAST(abs(v) AS {name}) AS v FROM ({DOUBLES}) UNION ALL SELECT '{high}'::{name}"
        for name, high in [
            ("UTINYINT", 255),
            ("USMALLINT", 65535),
            ("UINTEGER", 2**32 - 1),
            ("UBIGINT", 2**64 - 1),
            ("UHUGEINT", 2**128 - 1),
        ]
    },
    **{
        name: f"SELECT TRY_CAST(v AS {name}) AS v FROM ({DOUBLES})"
        for name in ("DECIMAL(4,1)", "DECIMAL(18,3)", "DECIMAL(38,10)", "FLOAT", "DOUBLE")
    },
    "DATE": "SELECT DATE '2000-01-01' + ((hash(i) % 4000000)::INTEGER - 2000000) AS v FROM range(400) t(i) "
    "UNION ALL SELECT unnest(['infinity', '-infinity', '5877642-06-25 (BC)', '5877642-06-25'])::DATE",
    "TIMESTAMP": TIMESTAMPS,
    **{
        name: f"SELECT TRY_CAST(v AS {name}) AS v FROM ({TIMESTAMPS})"
        for name in ("TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP_NS")
    },
    "TIME": "SELECT TIME '00:00:00' + to_microseconds((hash(i) % 86400000000)::BIGINT) AS v FROM range(400) t(i) "
    "UNION ALL SELECT unnest(['24:00:00', '00:00:00.000001'])::TIME",
    "UUID": "SELECT CAST(md5(i::VARCHAR) AS UUID) AS v FROM range(200) t(i)",
}


@pytest.fixture(scope="module")
def typed():
    db = duckdb.connect()
    for index, query in enumerate(TYPED_VALUES.values()):
        db.execute(f"CREATE TABLE typed_{index} AS {query}")
    yield db
    db.close()


@pytest.mark.parametrize("index", range(len(TYPED_VALUES)), ids=list(TYPED_VALUES))
def test_a_search_skips_only_the_columns_whose_text_cannot_hold_it(typed, index):
    table = f"typed_{index}"
    ((_, type_name, *_),) = typed.execute(f"DESCRIBE {table}").fetchall()
    shape = samples.text_shape(type_name)
    assert shape is not None, type_name
    texts = [
        text
        for (text,) in typed.execute(
            f"SELECT DISTINCT CAST(v AS VARCHAR) FROM {table} WHERE v IS NOT NULL"
        ).fetchall()
    ]
    assert len(texts) >= 2
    for text in texts:
        lowered = text.lower()
        assert not shape.lowercase or text == lowered, (type_name, text)
        for start in range(len(lowered)):
            for end in range(start + 1, len(lowered) + 1):
                assert shape.may_contain(lowered[start:end]), (type_name, text, lowered[start:end])
    # Parts of the printed values, in any case, and texts that only some types print.
    terms = {
        *(
            text[start : start + size]
            for text in texts[::7]
            for size in (1, 2, 4)
            for start in range(0, len(text), 3)
        ),
        *(text.upper() for text in texts[::11]),
        *("inf", "NaN", "-INF", "e+", "e-0", "(bc)", "(BC) 1", "infinity", "true", "FALSE", "ue", "tf", ".0"),
        *(
            "lyon",
            "M-012",
            "62.5",
            ":",
            " ",
            "-",
            "\u0130nf",
            "\u212a",
            "'",
            "%",
            "_",
            "2026-11",
            "5-",
            "+1",
            "--",
        ),
    }
    terms.discard("")
    for term in sorted(terms):
        searched = samples.search_condition([("v", type_name)], term, "$search")
        everything = "contains(lower(CAST(v AS VARCHAR)), lower($search))"
        found = typed.execute(
            f"SELECT count(*) FILTER (WHERE coalesce({searched}, false)), "
            f"count(*) FILTER (WHERE coalesce({everything}, false)) FROM {table}",
            {"search": term},
        ).fetchone()
        assert found is not None and found[0] == found[1], (type_name, term, searched)


@pytest.mark.parametrize("single_pass", [True, False], ids=["single_pass", "count_query"])
def test_a_search_counts_matching_rows_once(services, project, monkeypatch, single_pass):
    engine = services[3]
    statements: list[str] = []
    reading = results.reading

    class Recorded:
        def __init__(self, cursor):
            self.cursor = cursor

        def execute(self, query, *arguments):
            statements.append(query)
            return self.cursor.execute(query, *arguments)

    @contextmanager
    def recorded(context, datasets, timeout=None):
        with reading(context, datasets, timeout) as cursor:
            yield Recorded(cursor)

    monkeypatch.setattr(results, "reading", recorded)
    if not single_pass:
        monkeypatch.setattr(results, "SINGLE_PASS_ROWS", 29)

    def read(offset=0, limit=4, **sample):
        statements.clear()
        page = engine.preview(project, "dev", "checked", limit=limit, offset=offset, sample=Sample(**sample))
        counted = sum(query.endswith("SELECT count(*) FROM matched") for query in statements)
        return ids(page), page["matched_count"], page["filtered_count"], counted

    # Without a sample size, the page query counts the rows it searches once.
    assert read(search="RETAIL") == ([1, 4, 7, 10], 10, 10, 0 if single_pass else 1)
    assert read(4, search="RETAIL") == ([13, 16, 19, 22], 10, 10, 0)
    assert read(8, search="RETAIL") == ([25, 28], 10, 10, 0)
    assert read(search="RETAIL", order=[["amount", "desc"]]) == ([28, 25, 22, 19], 10, 10, 0)
    assert read(search="RETAIL", method="random", rows=3, seed=1)[1:] == (10, 3, 0)
    # A page shorter than the sample tells its size.
    assert read(limit=100, search="n1") == ([1, 6, 11, 21, 26], 5, 5, 0)
    assert read(limit=100, search="web", rows=2) == ([3, 6], 10, 2, 1)
    assert read(40, search="web", filter="amount > 100") == ([], 7, 7, 1)
    assert read(2, search="web", filter="amount > 100") == ([18, 21, 24, 27], 7, 7, 0)
    # Number columns are converted to text only when their text can hold the search.
    assert not any('CAST("amount" AS VARCHAR)' in query for query in statements)
    assert read(search="25") == ([25], 1, 1, 0)
    assert any('contains(CAST("amount" AS VARCHAR), lower($duckpad_search))' in query for query in statements)
    # Every amount ends with 0; NULL notes come last.
    assert read(search="0", order=[["note", "desc"], ["id", "asc"]]) == (
        [9, 14, 19, 29],
        30,
        30,
        0 if single_pass else 1,
    )


def test_random_samples_are_reproducible_with_their_seed(services, project):
    engine = services[3]

    def draw(seed):
        page = engine.preview(project, "dev", "checked", sample=Sample(method="random", rows=8, seed=seed))
        assert page["filtered_count"] == 8
        return sorted(ids(page))

    assert draw(7) == draw(7)
    assert any(draw(seed) != draw(7) for seed in (1, 2, 3))
    filtered = engine.preview(
        project, "dev", "checked", sample=Sample(method="random", rows=100, seed=3, filter="amount > 200")
    )
    assert filtered["filtered_count"] == filtered["matched_count"] == 10


def test_sample_filter_variables_are_bound_per_environment(services, project, tmp_path):
    store, _, _, engine = services
    page = engine.preview(project, "dev", "checked", sample=Sample(filter="amount >= {{ var.threshold }}"))
    assert page["matched_count"] == 21
    assert join_run(store, engine.launch(project, "prod")["id"])["status"] == "success"
    page = engine.preview(project, "prod", "checked", sample=Sample(filter="amount >= {{ var.threshold }}"))
    assert page["matched_count"] == 11
    with pytest.raises(Problem, match="not declared"):
        engine.preview(project, "dev", "checked", sample=Sample(filter="amount >= {{ var.missing }}"))
    with pytest.raises(Problem, match="outside quotes"):
        engine.preview(project, "dev", "checked", sample=Sample(filter="note = '{{ var.threshold }}'"))


@pytest.mark.parametrize(
    ("condition", "message"),
    [
        ("SELECT 1", "without a query"),
        ("amount IN (SELECT amount FROM read_csv('/etc/passwd'))", "without a query"),
        ("EXISTS (SELECT 1)", "without a query"),
        ("amount > 1; DROP TABLE x", "one SQL condition"),
        ("missing > 1", "Unknown column"),
        ("t.amount > 1", "Unknown column"),
        ("amount > ?", "without a query"),
        ("amount > $1", "without a query"),
        ("current_setting('threads') > 1", "cannot call"),
        ("amount >", "Invalid sample filter"),
    ],
)
def test_sample_filters_are_one_condition_on_the_dataset(services, project, condition, message):
    with pytest.raises(Problem, match=message):
        services[3].preview(project, "dev", "checked", sample=Sample(filter=condition))


def test_invalid_sample_settings(services, project):
    engine = services[3]
    for sample, message in (
        (Sample(order=[["missing", "asc"]]), "Unknown sort column"),
        (Sample(order=[["amount", "up"]]), "asc or desc"),
        (Sample(order=[["amount", "asc"], ["amount", "desc"]]), "once"),
        (Sample(rows=0), "between 1"),
        (Sample(rows=10_001), "between 1"),
        (Sample(method="last"), "first rows or a random"),
        (Sample(filter="amount > 'x'"), "Cannot read this sample"),
    ):
        with pytest.raises(Problem, match=message):
            engine.preview(project, "dev", "checked", sample=sample)
    # Lambdas and struct fields name their own variables.
    page = engine.preview(
        project, "dev", "checked", sample=Sample(filter="len(list_filter([amount], x -> x > 100)) > 0")
    )
    assert page["matched_count"] == 20


def test_slow_reads_stop_after_the_timeout(services, project, monkeypatch):
    engine = services[3]
    monkeypatch.setattr(samples, "READ_TIMEOUT", 0.2)
    context, dataset = engine.results.find_dataset(project, "dev", "checked")
    with (
        pytest.raises(Problem, match="took more than") as error,
        samples.reading(context, [dataset]) as cursor,
    ):
        cursor.execute(SLOW_QUERY).fetchall()
    assert error.value.status == 422
    assert not context.lineage
    monkeypatch.undo()
    # The next sample reads normally.
    assert engine.preview(project, "dev", "checked", sample=Sample(rows=1))["filtered_count"] == 1


def test_column_statistics_are_computed_once_per_result(services, project, tmp_path):
    store, projects, _, engine = services
    empty = engine.statistics(project, "dev", "checked")
    assert empty["statistics"] is None
    assert [c["name"] for c in empty["columns"]] == ["id", "channel", "amount", "note"]
    assert empty["schema"] is None
    computed = engine.compute_statistics(project, "dev", "checked")["statistics"]
    columns = computed["columns"]
    assert columns["id"]["unique"] and columns["id"]["min"] == "1" and columns["id"]["max"] == "30"
    assert sum(columns["amount"]["histogram"]) == 30
    assert {item["value"]: item["rows"] for item in columns["channel"]["top"]} == {
        "Web": 10,
        "Retail": 10,
        "Partner": 10,
    }
    assert columns["note"]["nulls"] == 23.33
    assert computed["count"] == 30
    # Other readers get the cached statistics of the same result generation.
    assert engine.statistics(project, "dev", "checked")["statistics"] == computed
    assert (
        engine.compute_statistics(project, "dev", "checked")["statistics"]["computed"] == computed["computed"]
    )
    snapshot = projects.snapshot(project)
    snapshot["bundle"]["node_sql"]["nodes/checked.sql"] = CODE.replace(
        "SELECT * FROM {{ source }};",
        "SELECT id, channel, CAST(amount AS DOUBLE) AS amount, 1 AS flag FROM {{ source }};",
    )
    projects.write(project, snapshot["revision"], bundle_to_files(snapshot["bundle"]))
    assert join_run(store, engine.launch(project, "dev")["id"])["status"] == "success"
    replaced = engine.statistics(project, "dev", "checked")
    assert replaced["statistics"] is None
    assert replaced["schema"]["added"] == ["flag"]
    assert replaced["schema"]["removed"] == ["note"]
    assert replaced["schema"]["retyped"] == [{"name": "amount", "before": "BIGINT", "after": "DOUBLE"}]


@pytest.mark.parametrize("isolated", [False, True], ids=["embedded", "isolated"])
def test_statistics_check_unique_values_exactly_and_skip_unbounded_histograms(tmp_path, isolated):
    instance = Services.open(tmp_path / "instance", enforce_access=isolated, isolated=isolated)
    try:
        # SUMMARIZE estimates 106 distinct values for these 107 identifiers.
        code = (
            "-- @output result\n"
            "SELECT n AS id, CASE WHEN n = 1 THEN 2 ELSE n END AS almost,"
            " CASE WHEN n = 2 THEN 'nan'::DOUBLE ELSE n END AS ratio,"
            " CASE WHEN n = 4 THEN DATE 'infinity' ELSE DATE '2026-01-01' + n::INTEGER END AS until"
            " FROM (SELECT unnest(range(1, 121)) AS n) WHERE n % 9 <> 0;"
        )
        flow = {"name": "Statistics", "nodes": [{"id": "values", "params": {}}], "edges": []}
        worktree = instance.projects.create(
            "Statistics",
            {
                "flow": flow,
                "templates": {},
                "node_sql": {"nodes/values.sql": code},
                "components": {},
                "documentation": {},
            },
        )["id"]
        run = join_run(instance.store, instance.engine.launch(worktree, "dev")["id"])
        assert run["status"] == "success", run
        columns = instance.engine.compute_statistics(worktree, "dev", "values")["statistics"]["columns"]
        assert columns["id"]["unique"] and columns["id"]["distinct"] == 107
        assert not columns["almost"]["unique"] and columns["almost"]["distinct"] == 106
        assert columns["id"]["nulls"] == 0
        assert columns["ratio"]["max"] == "nan" and "histogram" not in columns["ratio"]
        assert columns["until"]["max"] == "infinity" and "histogram" not in columns["until"]
    finally:
        instance.close()


def test_statistics_computation_can_be_canceled(services, project, monkeypatch):
    engine = services[3]
    started = threading.Event()
    original = engine.results._compute_statistics

    def slow(context, dataset, computation):
        def statistics(cursor, data):
            started.set()
            cursor.execute(SLOW_QUERY).fetchall()
            return {}

        monkeypatch.setattr("duckpad.execution.results.column_statistics", statistics)
        return original(context, dataset, computation)

    monkeypatch.setattr(engine.results, "_compute_statistics", slow)
    errors = []

    def compute():
        try:
            engine.compute_statistics(project, "dev", "checked")
        except Problem as error:
            errors.append(error)

    thread = threading.Thread(target=compute)
    thread.start()
    assert started.wait(10)
    wait_until(lambda: engine.cancel_statistics(project, "dev", "checked")["canceled"])
    thread.join(20)
    assert not thread.is_alive()
    assert [str(error) for error in errors] == ["Statistics computation canceled"]
    assert engine.statistics(project, "dev", "checked")["statistics"] is None
    assert engine.cancel_statistics(project, "dev", "checked") == {"canceled": False}


def test_failing_rows_are_recomputed_from_the_retained_result(services, project):
    store, projects, _, engine = services
    recorded = store.get("run", engine.preview(project, "dev", "checked")["run"])
    rows = engine.test_rows(project, "dev", "checked", "large_amount", limit=3)
    assert rows["filtered_count"] == 5
    assert [row["values"][0] for row in rows["rows"]] == [26, 27, 28]
    assert [c["name"] for c in rows["columns"]] == ["id", "channel", "amount", "note"]
    assert rows["severity"] == "warning"
    assert rows["output"] == "result"
    assert engine.test_rows(project, "dev", "checked", "positive")["filtered_count"] == 0
    assert engine.test_rows(project, "dev", "checked", "large_amount", offset=3)["rows"][0]["values"][0] == 29
    with pytest.raises(Problem, match="did not run"):
        engine.test_rows(project, "dev", "checked", "missing")
    # Rows are never stored with the run.
    assert store.get("run", rows["run"]) == recorded
    snapshot = projects.snapshot(project)
    snapshot["bundle"]["node_sql"]["nodes/checked.sql"] = CODE.replace("250", "260")
    projects.write(project, snapshot["revision"], bundle_to_files(snapshot["bundle"]))
    with pytest.raises(Problem, match="stale") as error:
        engine.test_rows(project, "dev", "checked", "large_amount")
    assert error.value.status == 409


def test_runs_record_each_output_duration(services, project):
    store, _, _, engine = services
    run = store.get("run", engine.preview(project, "dev", "checked")["run"])
    output = run["nodes"]["checked"]["outputs"]["result"]
    assert output["duration"] >= 0
    assert output["created"]


@pytest.fixture
def served(tmp_path):
    """An application, its signed-in administrator and a project whose results were computed."""
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/login", json={"username": "admin", "password": app.state.auth.initial_password}
            ).status_code
            == 200
        )
        worktree = client.post("/api/projects", json={"name": "Shared"}).json()
        services = app.state.services
        snapshot = services.projects.snapshot(worktree["id"])
        # Isolated SQL workers read only the project's resources.
        folder = services.store.paths.resources(worktree["project"])
        folder.mkdir(parents=True, exist_ok=True)
        files = bundle_to_files(bundle(folder / "orders.csv"))
        services.projects.write(worktree["id"], snapshot["revision"], files)
        run = client.post(f"/api/worktrees/{worktree['id']}/runs", json={"environment": "dev"}).json()
        assert join_run(services.store, run["id"])["status"] == "success"
        yield app, client, worktree, run


def test_readers_compute_statistics_and_read_failing_rows(served):
    app, client, worktree, _ = served
    reader = app.state.auth.create_user("reader", "individual-test-password", "member")
    app.state.access.member(worktree["project"], reader["id"], "reader")
    token = app.state.auth.login("reader", "individual-test-password", peer="reader")
    headers = {"authorization": "Bearer " + token, "cookie": ""}
    base = f"/api/worktrees/{worktree['id']}"
    response = client.get(
        base + "/preview/checked",
        params={"environment": "dev", "filter": "amount > 250", "order": '[["amount", "desc"]]'},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert [row["values"][0] for row in response.json()["rows"]] == [30, 29, 28, 27, 26]
    assert (
        client.get(
            base + "/preview/checked", params={"environment": "dev", "order": "{"}, headers=headers
        ).status_code
        == 400
    )
    drawn = client.get(
        base + "/preview/checked",
        params={"environment": "dev", "limit": 2, "columns": '["note", "channel"]'},
        headers=headers,
    )
    assert [column["name"] for column in drawn.json()["columns"]] == ["channel", "note"]
    assert [row["values"] for row in drawn.json()["rows"]] == [["Retail", "n1"], ["Partner", "n2"]]
    for invalid in ("channel", '{"channel": 1}', "[1]"):
        refused = client.get(
            base + "/preview/checked", params={"environment": "dev", "columns": invalid}, headers=headers
        )
        assert (refused.status_code, refused.json()["error"]) == (400, "Invalid column selection")
    computed = client.post(base + "/statistics/checked", params={"environment": "dev"}, headers=headers)
    assert computed.status_code == 200, computed.text
    assert computed.json()["statistics"]["columns"]["amount"]["max"] == "300"
    canceled = client.delete(base + "/statistics/checked", params={"environment": "dev"}, headers=headers)
    assert canceled.json() == {"canceled": False}
    failing = client.get(
        base + "/test-rows/checked/large_amount", params={"environment": "dev"}, headers=headers
    )
    assert failing.status_code == 200
    assert failing.json()["filtered_count"] == 5


def test_encoded_records_match_the_default_serialization():
    record = {
        "rows": [{"id": 0, "values": [1, "Web", None, 2.5, True]}],
        "label": "Relevés",
        # Values no result page holds still serialize as FastAPI would.
        "other": [date(2026, 12, 7), Decimal("6.50"), ("a", 1), Sample(rows=5)],
        7: "seven",
    }
    assert Encoded(record).body == JSONResponse(jsonable_encoder(record)).body
    with pytest.raises(ValueError, match="Out of range float"):
        Encoded({"value": float("nan")})


def test_result_pages_are_serialized_outside_the_event_loop(served, monkeypatch):
    app, client, worktree, run = served
    engine = app.state.services.engine
    threads = []
    render = Encoded.render

    def recorded(self, content):
        try:
            asyncio.get_running_loop()
            threads.append("event loop")
        except RuntimeError:
            threads.append("worker")
        return render(self, content)

    monkeypatch.setattr(Encoded, "render", recorded)
    base, environment = f"/api/worktrees/{worktree['id']}", {"environment": "dev"}
    page = client.get(base + "/preview/checked", params=environment)
    assert page.status_code == 200, page.text
    assert page.headers["content-type"] == "application/json"
    assert page.headers["cache-control"] == "no-store"
    assert page.json() == engine.preview(worktree["id"], "dev", "checked")
    assert client.get(base + "/status", params=environment).json() == engine.statuses(worktree["id"], "dev")
    record = app.state.services.store.get("run", run["id"])
    assert client.get(f"/api/runs/{run['id']}").json()["nodes"].keys() == record["nodes"].keys()
    columns = client.get(base + "/input-columns/checked", params=environment)
    assert columns.json() == engine.input_columns(worktree["id"], "dev", "checked", None)
    statistics = client.post(base + "/statistics/checked", params=environment)
    assert statistics.json() == engine.statistics(worktree["id"], "dev", "checked")
    failing = client.get(base + "/test-rows/checked/large_amount", params=environment)
    assert failing.json() == engine.test_rows(worktree["id"], "dev", "checked", "large_amount")
    assert threads == ["worker"] * 6
    # Expected failures keep their format.
    missing = client.get(base + "/preview/absent", params=environment)
    assert missing.status_code == 404 and set(missing.json()) == {"error", "detail"}


def test_polled_statuses_answer_304_while_they_are_unchanged(served):
    app, client, worktree, _ = served
    base, environment = f"/api/worktrees/{worktree['id']}", {"environment": "dev"}
    first = client.get(base + "/status", params=environment)
    tag = first.headers["etag"]
    assert tag.startswith('W/"')
    for held in (tag, tag.removeprefix("W/"), f'"other", {tag}'):
        unchanged = client.get(base + "/status", params=environment, headers={"If-None-Match": held})
        assert (unchanged.status_code, unchanged.content) == (304, b"")
        assert unchanged.headers["etag"] == tag
    run = client.post(base + "/runs", json={"environment": "dev"}).json()
    assert join_run(app.state.services.store, run["id"])["status"] == "success"
    changed = client.get(base + "/status", params=environment, headers={"If-None-Match": tag})
    assert changed.status_code == 200 and changed.headers["etag"] != tag
    assert changed.json()["nodes"]["checked"]["result_run"] == run["id"]


def test_json_responses_are_compressed_inside_the_authentication_middleware(served):
    _, client, worktree, run = served
    page = client.get(f"/api/worktrees/{worktree['id']}/preview/checked", params={"environment": "dev"})
    assert page.headers["content-encoding"] == "gzip"
    assert int(page.headers["content-length"]) < len(page.content)
    # Headers set around the routes still apply.
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-content-type-options"] == "nosniff"
    record = client.get(f"/api/runs/{run['id']}", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in record.headers
    assert int(record.headers["content-length"]) == len(record.content)


def test_statuses_carry_the_active_run_without_its_captured_definitions(services, project):
    store, _, _, engine = services
    record = store.get("run", engine.statuses(project, "dev")["nodes"]["checked"]["result_run"])
    assert record["nodes"]["checked"]["statements"] and record["definitions"] and record["flow"]
    engine.active[project] = {"id": record["id"]}
    try:
        active = engine.statuses(project, "dev")["active"]
    finally:
        engine.active.pop(project)
    # The run's view, without its connections: the run's own routes serve what it leaves out.
    assert active == run_view.progress_view(record)
    assert not {"connections", "definitions", "node_sql", "components", "flow"} & set(active)
    for node, state in active["nodes"].items():
        assert not {"statements", "outputs", "inputs", "parameters", "fingerprint"} & set(state)
        assert state["status"] == record["nodes"][node]["status"] == "success"
    assert active["status"] == "success" and active["id"] == record["id"]


def test_a_run_node_serves_the_results_header_and_log(served):
    app, client, _, run = served
    record = app.state.services.store.get("run", run["id"])
    response = client.get(f"/api/runs/{run['id']}/nodes/checked")
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["run"]["id"] == run["id"] and view["run"]["commit"] == record["commit"]
    assert view["run"]["requester"]["username"] == "admin"
    assert "nodes" not in view["run"] and "connections" not in view["run"]
    node = view["node"]
    assert node["status"] == "success" and node["started"] <= node["finished"]
    assert node["duration"] == record["nodes"]["checked"]["duration"]
    assert node["inputs"] == [{"node": "source", "port": "result", "count": 30}]
    assert node["outputs"]["result"]["count"] == 30 and node["outputs"]["result"]["column_count"] == 4
    assert [item["origin"]["name"] for item in node["results"]] == ["large_amount", "positive"]
    assert node["statements"][0]["sql"] and "table" not in node["statements"][0]
    assert node["artifact"] is False
    unknown = client.get(f"/api/runs/{run['id']}/nodes/missing")
    assert unknown.status_code == 404 and unknown.json()["error"] == "This run did not include this node"
    # The run's view leaves the statements and outputs of its nodes to this route.
    detail = client.get(f"/api/runs/{run['id']}").json()
    assert detail["nodes"]["checked"].keys() == {
        "label",
        "status",
        "started",
        "finished",
        "duration",
        "results",
    }
    definitions = client.get(f"/api/runs/{run['id']}/definitions").json()
    assert definitions["node_sql"] == {"nodes/checked.sql": CODE}
    assert definitions["flow"]["nodes"][1]["id"] == "checked"
    assert set(definitions) == {"flow", "templates", "node_sql", "components"}
