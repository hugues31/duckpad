"""Inspection contexts must never execute a source or silently choose another key."""

import threading

import pytest
from helpers import join_run
from test_partitions import bundle

from duckpad.run_view import RunNode, node_detail
from duckpad.util import Problem


def test_partition_reads_preserve_live_results_after_resource_changes(services, monkeypatch):
    store, projects, _, engine = services
    worktree = projects.create("Retained partitions", bundle())["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    selection = {"manifest": run["partitions"]["manifest"], "partition_mode": "all"}
    context = engine.context(worktree, "dev")
    database = context.db
    retained = set(context.datasets)
    entered, release = threading.Event(), threading.Event()
    compute = engine.runs.nodes.compute

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return compute(*args, **kwargs)

    monkeypatch.setattr(engine.runs.nodes, "compute", pause)
    active = engine.launch(worktree, "dev")
    try:
        assert entered.wait(10)
        engine.configure_sql_resources({"threads": 2, "memory_limit": "1GiB"})
        preview = engine.preview(worktree, "dev", "transform", partition_context=selection)
        assert len(preview["rows"]) == 3
        assert engine.context(worktree, "dev") is context
        assert context.db is database and not database.closed
        assert retained <= context.datasets.keys()
    finally:
        release.set()
    assert join_run(store, active["id"])["status"] == "success"


def test_explicit_contexts_paging_and_retained_reads(services, monkeypatch):
    store, projects, _, engine = services
    worktree = projects.create("Partition inspection", bundle())["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    manifest = run["partitions"]["manifest"]

    def never(*args, **kwargs):
        raise AssertionError("Inspection must not execute nodes")

    monkeypatch.setattr(engine.runs.nodes, "compute", never)
    page = engine.partitions.page(worktree, "dev", node="transform", limit=1)
    assert page["entries"][0]["key"]["value"] == "a"
    second = engine.partitions.page(worktree, "dev", node="transform", limit=1, cursor=page["next_cursor"])
    assert second["entries"][0]["key"]["value"] == "b"
    assert second["next_cursor"] is None
    with pytest.raises(Problem, match="cursor"):
        engine.partitions.page(worktree, "dev", node="source", cursor=page["next_cursor"])
    selected = {"manifest": manifest, "partition_id": page["entries"][0]["partition_id"]}
    with pytest.raises(Problem, match="Output `typo` not found on `transform`; outputs: `result`") as error:
        engine.statistics(worktree, "dev", "transform", "typo", partition_context=selected)
    assert error.value.status == 404
    rows = engine.preview(worktree, "dev", "transform", partition_context=selected)
    assert [r["values"] for r in rows["rows"]] == [[10, "one"], [10, "one"]]
    assert rows["partition_context"] == selected
    # The Log tab reads the key's executed statements from its attempt, not from each page.
    assert "executed_sql" not in rows
    record, state = engine.partitions.attempt(worktree, "dev", "transform", selected)
    assert state["statements"]
    # The attempt keeps its input generations under `inputs`; its Log view leaves them out.
    attempt = RunNode.model_validate(node_detail(record, state))
    assert attempt.node.statements and attempt.node.inputs == []
    missing, lookup = engine.input_columns(worktree, "dev", "transform", partition_context=selected)["inputs"]
    assert missing["columns"] is None
    assert lookup["columns"] == [{"name": "rate", "type": "INTEGER"}]
    retained = {**selected, "partition_id": second["entries"][0]["partition_id"]}
    columns, _ = engine.input_columns(worktree, "dev", "transform", partition_context=retained)["inputs"]
    assert columns["origin"] == "result"
    assert (
        columns["columns"] == engine.preview(worktree, "dev", "source", partition_context=retained)["columns"]
    )
    with pytest.raises(Problem, match="explicit partition manifest"):
        engine.preview(worktree, "dev", "transform")
    with pytest.raises(Problem, match="Select one"):
        engine.preview(worktree, "dev", "transform", partition_context={**selected, "partition_mode": "all"})
    with pytest.raises(Problem, match="does not belong"):
        engine.preview(worktree, "prod", "transform", partition_context=selected)
    all_keys = {"manifest": manifest, "partition_mode": "all"}
    preview = engine.preview(worktree, "dev", "transform", partition_context=all_keys)
    assert [r["values"] for r in preview["rows"]] == [[10, "one"], [10, "one"], [20, "two"]]
    statements = engine.compile(
        worktree, "dev", "source", partition=engine.partitions.compile_entry(worktree, "dev", all_keys)
    )
    assert statements[0]["partition_plan"]
    assert statements[0]["bindings"]["dp_partition_key"] is None


def test_eviction_is_honest_and_all_is_incomplete(services):
    store, projects, _, engine = services
    worktree = projects.create("Preview retention", bundle())["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    page = engine.partitions.page(worktree, "dev", node="source")
    selected = {"manifest": run["partitions"]["manifest"], "partition_id": page["entries"][0]["partition_id"]}
    with pytest.raises(Problem) as refused:
        engine.preview(worktree, "dev", "source", partition_context=selected)
    assert refused.value.detail == {"code": "partition_not_retained"}
    preview = engine.preview(
        worktree,
        "dev",
        "source",
        partition_context={"manifest": selected["manifest"], "partition_mode": "all"},
    )
    assert preview["incomplete"] == {"available": 1, "total": 2}
    assert preview["status"] == "stale"


def test_input_columns_keep_healthy_ports_when_a_partition_failed(services, monkeypatch):
    store, projects, _, engine = services
    worktree = projects.create("Failed input partition", bundle())["id"]
    run = join_run(store, engine.launch(worktree, "dev")["id"])
    load = engine.partitions.load

    def failed_input(worktree, environment, node, port, context):
        if node == "source":
            raise Problem("boom", 409)
        return load(worktree, environment, node, port, context)

    monkeypatch.setattr(engine.partitions, "load", failed_input)
    entries = engine.input_columns(
        worktree, "dev", "transform", partition_context={"manifest": run["partitions"]["manifest"]}
    )["inputs"]
    assert entries[1]["input"] == "lookup"
    assert entries[1]["columns"] == [{"name": "rate", "type": "INTEGER"}]
