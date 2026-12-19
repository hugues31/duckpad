"""Runs as the internal API serves them: typed views, never the stored records."""

from fastapi import Request

from .. import run_view
from ..store import Store
from ..types import Record
from .http import Encoded, typed


def visible_run(record: Record, request: Request) -> Record:
    """A run as the signed-in account may read it: instance administrators also see connection settings."""
    return run_view.run_view(record, admin=request.state.user["role"] == "admin")


def run_page(store: Store, rows: list[Record], limit: int) -> Encoded:
    """Summaries of `limit` runs; `rows` holds one more when another page follows, which a cursor opens."""
    page = typed(list[run_view.RunSummary], [run_view.run_summary(row) for row in rows[:limit]])
    if len(rows) > limit:
        page.headers["X-Next-Cursor"] = store.run_cursor(rows[limit - 1])
    return page
