"""Differential SELECT inventory over immutable DuckDB relations on each pytest shard."""

import json
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

import duckdb
import pytest
from lineage_inventory import ALL_EXACT, DISTINCT_ROWS, DUPLICATE_ROWS, RAW, inputs
from sqlglot import exp
from test_trace import materialize

from duckpad.column_analysis import Incomplete, analyze
from duckpad.datasets import Context, Dataset
from duckpad.materialize import drop_relations, plan_materialization, publish_view
from duckpad.projection import lineage_source
from duckpad.row_impact_match import Matcher
from duckpad.set_stages import capture_stages
from duckpad.sql_groups import parse_query
from duckpad.sqlast import sql as render_sql
from duckpad.templates import parse_block
from duckpad.trace import Coverage, TraceQuery
from duckpad.trace.coverage import metadata_rows
from duckpad.util import clean, qi


@pytest.fixture(scope="module", params=[False, True], ids=["distinct", "duplicates"])
def inventory(request):
    with duckdb.connect(config={"threads": 1}) as db:
        ctx = Context("inventory", "dev", db)
        for name, query in inputs(request.param).items():
            materialize(ctx, name, query, source=True)
        yield ctx, request.param


def publish(ctx, sql, sources):
    db = ctx.db
    statement = {"sql": sql, "table": "result", "bindings": {}}

    def dataset(port, name, columns, storage, **kwargs):
        return Dataset(
            id=name,
            node="result",
            port=port,
            run="run",
            columns=columns,
            storage=storage,
            fingerprint="inventory",
            **kwargs,
        )

    def compose(tree, columns):
        return capture_stages(db, statement, tree, columns, sources, dataset, [])

    plan = plan_materialization(db, statement, sources, compose=compose)
    db.execute(plan["sql"])
    cols, mapping, _ = publish_view(db, "result", plan)
    stages = plan.get("stages", [])
    ctx.datasets.update((d.id, d) for d in stages)
    out = dataset(
        "result",
        "result",
        cols,
        plan["storage"],
        query=sql,
        bindings={},
        count=db.execute("SELECT count(*) FROM result").fetchone()[0],
        dependencies={d.id: d.id for d in [*sources.values(), *stages]},
        column_map=mapping,
        **{
            k: plan[k]
            for k in (
                "witnesses",
                "groups",
                "volatile_values",
                "volatile_branches",
                "set_query",
                "append_boundary",
                "pivot_labels",
            )
            if k in plan
        },
    )
    ctx.datasets[out.id] = out
    return out


def native_rows(records):
    return Counter(json.dumps(clean(row), sort_keys=True) for row in records)


def verify(ctx, name, sql, duplicates):
    tree = parse_query(sql)
    sources = {t.name: ctx.datasets[t.name] for t in tree.find_all(exp.Table) if t.name in ctx.datasets}
    db = ctx.db
    if duplicates and name == "subqueries-14":
        # A scalar lookup returning both identical matches must fail on both paths.
        with pytest.raises(duckdb.InvalidInputException, match="More than one row"):
            db.execute(sql).fetchall()
        with pytest.raises(duckdb.InvalidInputException, match="More than one row"):
            publish(ctx, sql, sources)
        return
    if name == "volatile-02":
        db.execute("BEGIN")  # NOW() is stable within a transaction.
    native = db.execute(sql).fetchall()
    sql = render_sql(parse_block(sql))
    out = publish(ctx, sql, sources)
    if name == "volatile-02":
        db.execute("COMMIT")
    rows = db.execute("SELECT * FROM result").fetchall()
    cols = [c["name"] for c in out.columns]
    assert [(c["name"], c["type"]) for c in out.columns] == [
        r[:2] for r in db.execute("DESCRIBE " + sql).fetchall()
    ]
    if name == "volatile-03":
        # The independent SUM(random()) execution draws new values for the same groups.
        assert Counter(k for k, _ in rows) == Counter(k for k, _ in native)
        sizes = dict(db.execute("SELECT k, count(*) FROM items GROUP BY k").fetchall())
        assert all(0 <= value < sizes[k] for k, value in rows)
    else:
        assert native_rows(rows) == native_rows(native)
        if tree.args.get("order") and "ORDER BY ALL" in sql.upper():
            assert clean(rows) == clean(native)

    incomplete = defaultdict(set)
    static = {}
    schema = {n: {c["name"]: c["type"] for c in d.columns} for n, d in sources.items()}
    pivots = [d for d in [out, *(ctx.datasets[k] for k in out.dependencies)] if d.pivot_labels is not None]
    pivot = (
        {"labels": pivots[0].pivot_labels, "names": [c["name"] for c in pivots[0].columns]}
        if len(pivots) == 1
        else None
    )
    try:
        definitions = analyze(sql, schema, output_names=cols, pivot_schema=pivot)
        if [d["name"].lower() for d in definitions] != [c.lower() for c in cols]:
            incomplete["static"].add("outside_cell_lineage" if metadata_rows(tree) else "not_covered")
        else:
            for col, definition in zip(cols, definitions, strict=True):
                static[col] = set(definition["refs"]).union(*(s["refs"] for s in definition["selection"]))
    except Incomplete:
        incomplete["static"].add("outside_cell_lineage" if metadata_rows(tree) else "not_covered")

    reach = {}
    for n, source in sources.items():
        for i in range(source.count):
            try:
                matcher = Matcher(ctx, db, out, source, i)
                q, params, meta = matcher.match()
                hits = {r[0] for r in db.execute(q, params).fetchall()}
                if not hits and not meta.get("reason"):
                    matcher.rejection()
                reach[n, i] = hits
            except Coverage as exc:
                incomplete["impact"].add(exc.category)

    @cache
    def stored(dataset, column):
        d = ctx.datasets[dataset]
        return dict(
            db.execute(f"SELECT rowid, to_json({qi(d.stored(column))}) FROM {qi(d.relation)}").fetchall()
        )

    @cache
    def origins(dataset, row, column):
        d = ctx.datasets[dataset]
        if dataset in sources:
            return {(dataset, row, column)}
        if lineage_source(d):
            return set()
        tracer = TraceQuery(ctx, db, d, row)
        index = [c["name"] for c in d.columns].index(column)
        part = tracer.trace(tracer.normalize(d), index)
        # For COUNT(DISTINCT), this relation contains the cells of all groups.
        cells = set()
        for branch in part.contributions.branches:
            for source_id, _, _, i, field, value, _ in db.execute(
                branch.query.sql(dialect="duckdb")
            ).fetchall():
                assert value == stored(source_id, field)[i]
                cells.update(origins(source_id, i, field))
        return cells

    for i in range(len(rows)):
        for col in cols:
            try:
                cells = origins(out.id, i, col)
            except Coverage as exc:
                incomplete["origin"].add(exc.category)
                continue
            for source, row, field in cells:
                # A window can read neighbors of the row Impact carries.
                if (source, row) in reach and not tree.find(exp.Window):
                    assert i in reach[source, row], (i, col, source, row)
                # COUNT(*) represents an occurrence by the first column of its source.
                count_star = any(isinstance(c.this, exp.Star) for c in tree.find_all(exp.Count))
                if col in static and not (count_star and field == sources[source].columns[0]["name"]):
                    assert (source, field) in static[col], (col, static[col])
    expected = DUPLICATE_ROWS if duplicates else DISTINCT_ROWS
    for dimension, status in zip(("origin", "impact", "static"), expected.get(name, ALL_EXACT), strict=True):
        assert incomplete[dimension] == ({status} if status != "exact" else set()), dimension


CASES = [
    pytest.param(f"{family}-{index:02}", entry, id=f"{family}-{index:02}")
    for family, entries in RAW.items()
    for index, entry in enumerate(entries)
]


@pytest.mark.parametrize(("name", "sql"), CASES)
def test_extended_inventory(inventory, name, sql):
    ctx, duplicates = inventory
    case = Context(ctx.worktree, ctx.environment, ctx.db, datasets=dict(ctx.datasets))
    try:
        verify(case, name, sql, duplicates)
    finally:
        for key in reversed(case.datasets):
            if key not in ctx.datasets:
                d = case.datasets[key]
                drop_relations(ctx.db, d.table, d.relation)


@pytest.mark.parametrize(
    ("family", "index"),
    [
        *(("select-list", i) for i in [5, 6, 7]),
        *(("table-functions", i) for i in [0, 1, 2, 3, 4, 5, 6, 8]),
    ],
)
def test_expansion_inventory_with_a_null_element(family, index):
    with duckdb.connect(config={"threads": 1}) as db:
        ctx = Context("inventory", "dev", db)
        # Keep the exact duplicate rows, repeated elements, empty and NULL lists.
        materialize(ctx, "items", inputs(True)["items"].replace("[3]", "[NULL]"), source=True)
        verify(ctx, f"{family}-{index:02}", RAW[family][index], True)


def test_extended_inventory_rates():
    names = {f"{family}-{n:02}" for family, entries in RAW.items() for n in range(len(entries))}
    assert len(names) == 224
    assert DISTINCT_ROWS.keys() <= names and DUPLICATE_ROWS.keys() <= names
    doc = (Path(__file__).resolve().parents[1] / "docs" / "LINEAGE.md").read_text(encoding="utf-8")
    for i, dimension in enumerate(("Origin", "Impact", "Column")):
        counts = Counter()
        for name in names:
            statuses = {expected.get(name, ALL_EXACT)[i] for expected in (DISTINCT_ROWS, DUPLICATE_ROWS)}
            statuses.discard("exact")
            assert len(statuses) <= 1
            counts[next(iter(statuses), "exact")] += 1
        exact, ambiguous, outside = (counts[k] for k in ("exact", "ambiguous", "outside_cell_lineage"))
        eligible = len(names) - ambiguous - outside
        assert (
            f"| Extended | {dimension} | {exact}/224 ({exact / 224:.1%}) | {ambiguous} | {outside} | "
            f"{exact}/{eligible} ({exact / eligible:.1%}) |"
        ) in doc
