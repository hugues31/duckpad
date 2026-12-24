"""The catalog tools: published datasets, for the assistant, external agents and Catalog only tokens.

They are the only tools a Catalog only token opens, so they take no branch and no environment, and
answer nothing about a project to an account outside it. Their arguments beyond the first ones are
optional: later releases add some.
"""

import json
from typing import Literal

from pydantic_ai import RunContext

from ..util import Problem
from ..verified_questions import normalized
from .arguments import CatalogFilter, CatalogPeriod
from .registry import tool
from .tools import MAX_COLUMNS, MAX_RESULT_CHARS, MAX_TEXT_CHARS, Dependencies

# Matching columns that a search result shows.
MATCHING_COLUMNS = 5
# Tests and launch values that a description lists, and items of a list, a map or a struct in a value.
MAX_LISTED = 50
# Characters of the verified questions that a description lists: a search finds the others.
MAX_QUESTIONS_CHARS = 4000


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


def allowed(result, config):
    """A dataset without its verified questions when the assistant may not read data.

    Their filters hold values of the data, and nothing could run their queries.
    """
    if config["allow_data"]:
        return result
    return {key: value for key, value in result.items() if key != "verified_questions"}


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

    Start here for a business question. The words are searched in names, measures, columns and
    descriptions; results that hold the most words come first, with the measures and columns that
    matched, and the verified_questions, whose query a person checked. An empty query lists
    everything. A result of type dataset is ready to use: pass its dataset identifier to
    describe_dataset, column_values and query_catalog. Tables and files are only described here:
    query_catalog cannot read them.
    """
    user, config = ctx.deps.check()
    catalog = ctx.deps.services.engine.agent_catalog
    hits = catalog.find(user, query)
    offset = max(0, offset)
    page = hits[offset : offset + max(1, min(limit, 50))]
    items = fitting(allowed(catalog.presented(hit, MATCHING_COLUMNS), config) for hit in page)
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
    """Read all about a published dataset: meaning, measures, columns, freshness, run, version and tests.

    Call it before query_catalog. measures are the figures its owners define, with their formula and
    synonyms: use them rather than your own formula. relationships lead to other datasets: group or
    filter by a column of one as name.column. grain is what one row is, default_date the column that
    a period reads, and notes are written for you. verified_questions are questions whose answer a
    person checked: when one asks the same as yours, pass its query to query_catalog, with your own
    dates or filters if they differ. columns gives the exact names and types. It lists
    at most 50 columns: column_count is their total, and next_column_offset, passed as
    column_offset, gives the next ones. updated is the date of the data: cite it in an answer.
    """
    user, config = ctx.deps.check()
    result = allowed(ctx.deps.services.engine.agent_catalog.describe(user, dataset), config)
    record_dataset(ctx, user, result["dataset"])
    columns, offset = result.pop("columns"), max(0, column_offset)
    listed = fitting(columns[offset : offset + MAX_COLUMNS])
    end = offset + len(listed)
    for key in ("tests", "launch_values"):
        if key in result:
            values = result[key]
            result[key] = dict(list(values.items())[:MAX_LISTED]) if key != "tests" else values[:MAX_LISTED]
    measures, questions = result.pop("measures"), result.pop("verified_questions", [])
    result["measures"] = fitting(measures)
    if len(result["measures"]) < len(measures):
        result["other_measures"] = [measure["name"] for measure in measures[len(result["measures"]) :]]
    result["verified_questions"] = fitting(questions, MAX_QUESTIONS_CHARS)
    if len(result["verified_questions"]) < len(questions):
        result["note"] = (
            f"{len(questions) - len(result['verified_questions'])} more verified questions: search_catalog "
            "finds those that hold the words of a question."
        )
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
def query_catalog(
    ctx: RunContext[Dependencies],
    sql: str = "",
    limit: int = 50,
    dataset: str = "",
    measures: list[str] | None = None,
    group_by: list[str] | None = None,
    filters: list[CatalogFilter] | None = None,
    period: CatalogPeriod | None = None,
    order: list[tuple[str, Literal["asc", "desc"]]] | None = None,
) -> dict:
    """Compute declared measures of a published dataset, or run one read-only SELECT.

    Prefer measures: pass dataset and measures, as describe_dataset names them, and Duckpad writes
    the SQL. group_by lists columns: region, customers.segment through the relationship customers,
    or order_date:month (day, week, month, quarter or year). filters choose rows before they are
    summed up; as in SQL, != and not_in leave out rows without a value. period keeps days from start
    to end, both included, such as 2026-07-01 to 2026-09-30 for the third quarter. order sorts by
    measures and groups, such as [["margin_rate", "desc"]]. Never add up or average the rates of
    several rows: ask again with other groups.
    When no measure answers, write DuckDB SQL in sql instead, naming each dataset by its identifier,
    such as FROM order_margin: one SELECT, joins included, with functions that compute values. Tell
    then that you wrote the SQL.
    truncated tells that there were more rows. An error explains what to correct. datasets gives the
    origin of each dataset read: cite its name and its updated date in the answer, and the measures.
    """
    user, config = ctx.deps.check(data=True)
    catalog, limit = ctx.deps.services.engine.agent_catalog, max(1, min(limit, config["max_rows"]))
    asked = {
        "measures": measures or [],
        "group_by": group_by or [],
        "filters": [item.model_dump(exclude_unset=True) for item in filters or []],
        "period": period.model_dump(exclude_none=True) if period else None,
        "order": order or [],
    }
    if sql.strip():
        if dataset.strip() or any(asked.values()):
            raise Problem("Pass either sql alone, or a dataset with its measures", 422)
        result = catalog.query(user, sql, limit)
    elif dataset.strip():
        result = catalog.measure(user, dataset, asked, limit)
    else:
        raise Problem("Pass a dataset with its measures, or one SELECT query in sql", 422)
    for source in result["datasets"]:
        record_dataset(ctx, user, source["dataset"])
    count = len(result["columns"])
    if count > MAX_COLUMNS:
        raise Problem(f"The query returns {count} columns: select at most {MAX_COLUMNS}", 422)
    query = {"sql": sql} if sql.strip() else {**asked, "order": [list(item) for item in asked["order"]]}
    ctx.deps.answer = {"query": normalized({**query, "limit": limit}), **result}
    rows = fitting(result["rows"])
    result["truncated"] = result["truncated"] or len(rows) < len(result["rows"])
    return {**result, "rows": rows}
