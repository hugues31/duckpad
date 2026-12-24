"""The catalog tools: published datasets, for the assistant, external agents and Catalog only tokens.

They are the only tools a Catalog only token opens, so they take no branch and no environment, and
answer nothing about a project to an account outside it. Their arguments beyond the first ones are
optional: later releases add some.
"""

import json

from pydantic_ai import RunContext

from ..util import Problem
from .registry import tool
from .tools import MAX_COLUMNS, MAX_RESULT_CHARS, MAX_TEXT_CHARS, Dependencies

# Matching columns that a search result shows.
MATCHING_COLUMNS = 5
# Tests and launch values that a description lists, and items of a list, a map or a struct in a value.
MAX_LISTED = 50


def shortened(value):
    """A value whose long texts and collections keep their first characters and items."""
    if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
        return value[:MAX_TEXT_CHARS] + "… [truncated]"
    if isinstance(value, dict):
        kept = {key: shortened(item) for key, item in list(value.items())[:MAX_LISTED]}
        return kept if len(value) <= MAX_LISTED else {**kept, "…": f"[{len(value) - MAX_LISTED} more]"}
    if isinstance(value, list):
        kept = [shortened(item) for item in value[:MAX_LISTED]]
        return kept if len(value) <= MAX_LISTED else [*kept, f"… [{len(value) - MAX_LISTED} more]"]
    return value


def fitting(items, budget=MAX_RESULT_CHARS):
    """The first items that hold in a response, at least one, with long texts and collections cut."""
    kept, size = [], 0
    for item in items:
        item = shortened(item)
        size += len(json.dumps(item, default=str))
        if kept and size > budget:
            break
        kept.append(item)
    return kept


def record_dataset(ctx, user, identity):
    """Record the read of a dataset, so that later turns check again that its reader may open it."""
    datasets = ctx.deps.services.engine.published_datasets
    record = datasets.get(user, identity)
    # The project is only named to its members (see `Dependencies.require_reads`).
    member = datasets.role(user, record["project"]) is not None
    scope = {"project": record["project"]} if member else {}
    ctx.deps.read(ctx.tool_call_id, f"dataset:{identity}", dataset=identity, **scope)


@tool(mcp="catalog")
def search_catalog(ctx: RunContext[Dependencies], query: str = "", offset: int = 0, limit: int = 20) -> dict:
    """Find data by business words: published datasets first, then tables and files of connections.

    Start here for a business question. The words are searched in names, columns and descriptions;
    results that hold the most words come first, with the columns that matched. An empty query
    lists everything. A result of type dataset is ready to use: pass its dataset identifier to
    describe_dataset, column_values and query_catalog. Tables and files are only described here:
    query_catalog cannot read them.
    """
    user, _ = ctx.deps.check()
    catalog = ctx.deps.services.engine.agent_catalog
    hits = catalog.find(user, query)
    offset = max(0, offset)
    page = hits[offset : offset + max(1, min(limit, 50))]
    items = fitting(catalog.presented(hit, MATCHING_COLUMNS) for hit in page)
    for hit in page[: len(items)]:
        if hit.type == "dataset":
            record_dataset(ctx, user, hit.record["id"])
        else:
            ctx.deps.read(ctx.tool_call_id, f"connection:{hit.record['id']}", connection=hit.record["id"])
    end = offset + len(items)
    result = {"items": items, "total": len(hits), "next_offset": end if end < len(hits) else None}
    if not any(hit.type == "dataset" for hit in hits):
        result["note"] = (
            "No published dataset matches. Try other words, or an empty query to list them all."
            if query.strip()
            else "No published dataset is open to this account."
        )
    return result


@tool(mcp="catalog")
def describe_dataset(ctx: RunContext[Dependencies], dataset: str, column_offset: int = 0) -> dict:
    """Read all about a published dataset: meaning, columns, freshness, run, version and tests.

    Call it before query_catalog, for the exact column names, their types and definitions. It lists
    at most 50 columns: column_count is their total, and next_column_offset, passed as
    column_offset, gives the next ones. updated is the date of the data: cite it in an answer.
    """
    user, _ = ctx.deps.check()
    result = ctx.deps.services.engine.agent_catalog.describe(user, dataset)
    record_dataset(ctx, user, result["dataset"])
    columns, offset = result.pop("columns"), max(0, column_offset)
    listed = fitting(columns[offset : offset + MAX_COLUMNS])
    end = offset + len(listed)
    for key in ("tests", "launch_values"):
        if key in result:
            values = result[key]
            result[key] = dict(list(values.items())[:MAX_LISTED]) if key != "tests" else values[:MAX_LISTED]
    return {
        **shortened(result),
        "columns": listed,
        "column_count": len(columns),
        "next_column_offset": end if end < len(columns) else None,
    }


@tool(needs="data", mcp="catalog")
def column_values(
    ctx: RunContext[Dependencies], dataset: str, column: str, search: str = "", limit: int = 50
) -> dict:
    """List the distinct values of a dataset's column with their number of rows, most frequent first.

    Use it before filtering, to write a value exactly as the data holds it. Set search to keep the
    values that contain a text, whatever its case and accents. Numbers and dates also give their
    min and max. truncated tells that there are more values: search for the one you need.
    """
    user, config = ctx.deps.check(data=True)
    result = ctx.deps.services.engine.agent_catalog.values(
        user, dataset, column, search, max(1, min(limit, config["max_rows"]))
    )
    record_dataset(ctx, user, result["dataset"])
    values = fitting(result["values"])
    result["truncated"] = result["truncated"] or len(values) < len(result["values"])
    return {**shortened(result), "values": values}


@tool(needs="data", mcp="catalog")
def query_catalog(ctx: RunContext[Dependencies], sql: str = "", limit: int = 50) -> dict:
    """Run one read-only SELECT on published datasets, joins included, and get rows with their origin.

    Write DuckDB SQL and name each dataset by its identifier, such as FROM order_margin. Read
    describe_dataset first. Compute totals, ratios and groups in SQL: few rows come back, and
    truncated tells that there were more. Only published datasets can be read, with functions
    that compute values: no file, no other table, no other statement. An error explains what to
    correct. datasets gives the origin of each dataset read: cite its name and its updated date
    in the answer, and tell that you wrote the SQL.
    """
    user, config = ctx.deps.check(data=True)
    result = ctx.deps.services.engine.agent_catalog.query(user, sql, max(1, min(limit, config["max_rows"])))
    for source in result["datasets"]:
        record_dataset(ctx, user, source["dataset"])
    count = len(result["columns"])
    if count > MAX_COLUMNS:
        raise Problem(f"The query returns {count} columns: select at most {MAX_COLUMNS}", 422)
    rows = fitting(result["rows"])
    result["truncated"] = result["truncated"] or len(rows) < len(result["rows"])
    return {**result, "rows": rows}
