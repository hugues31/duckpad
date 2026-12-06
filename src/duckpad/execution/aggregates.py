"""Structured, read-only aggregates over the public columns of a retained generation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..datasets import Dataset
from ..util import Problem, qi
from .samples import sample_order


class Measure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    function: Literal["count", "count_distinct", "sum", "avg", "min", "max"]
    column: str | None = None
    alias: str | None = Field(default=None, min_length=1)

    @property
    def name(self) -> str:
        return self.alias or (self.function if self.column is None else f"{self.function}_{self.column}")

    def expression(self) -> str:
        if self.column is None:
            if self.function == "count":
                return "COUNT(*)"
            raise Problem(f"{self.function} requires a column", 422)
        if self.function == "count_distinct":
            return f"COUNT(DISTINCT {qi(self.column)})"
        return f"{self.function.upper()}({qi(self.column)})"


def aggregate_query(
    dataset: Dataset,
    group_by: list[str],
    measures: list[Measure],
    condition: str,
    order: list[list[str]],
) -> tuple[str, list[str]]:
    """Build a grouped query and its ordered output names after checking every requested field."""
    names = {column["name"] for column in dataset.columns}
    for column in [*group_by, *(m.column for m in measures if m.column is not None)]:
        if column not in names:
            raise Problem(f"Unknown aggregate column: {column}", 422)
    if not measures:
        raise Problem("Specify at least one measure", 422)

    fields = [*group_by, *(measure.name for measure in measures)]
    if len({name.casefold() for name in fields}) != len(fields):
        raise Problem("Group keys and measure names must be distinct. Give repeated measures an alias.", 422)
    projection = [*map(qi, group_by), *(f"{m.expression()} AS {qi(m.name)}" for m in measures)]
    ordering = sample_order(order, fields)
    # Group keys uniquely identify groups, including ties on a requested measure.
    sorted_columns = {column for column, _ in ordering}
    ordering.extend((column, "asc") for column in group_by if column not in sorted_columns)
    query = f"SELECT {', '.join(projection)} FROM {qi(dataset.table)}"
    if condition:
        query += f" WHERE ({condition})"
    if group_by:
        query += " GROUP BY " + ", ".join(map(qi, group_by))
    if ordering:
        query += " ORDER BY " + ", ".join(f"{qi(col)} {direction} NULLS LAST" for col, direction in ordering)
    return query, fields
