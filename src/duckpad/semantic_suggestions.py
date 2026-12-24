"""Definitions that a flow already holds: suggestions for the semantics of a published output.

An aggregate after the output suggests measures, a join suggests a relationship to another published
dataset, and a uniqueness test suggests what one row is. They are read from the analysis of columns,
without a model and without running anything; a person accepts or dismisses each of them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from . import measures
from .reshape import identifier_key
from .semantics import MAX_FORMULA_LENGTH, MAX_NAME_LENGTH
from .sql_groups import LineageDuckDB
from .sqlast import sql
from .types import Record
from .util import Problem

Output = tuple[str, str]
Column = tuple[str, str, str]
# Measures shown at once, in the order of the flow.
MAX_MEASURES = 12


@dataclass(frozen=True)
class Target:
    """Another published dataset: the output it names, and the columns its readers get."""

    dataset: str
    name: str
    output: Output
    columns: frozenset[str]


@dataclass
class Found:
    measures: list[Record] = field(default_factory=list)
    relationships: list[Record] = field(default_factory=list)


def canonical(formula: str) -> str:
    """A formula in one spelling, to compare two of them whatever their case and spaces."""
    try:
        tree = sqlglot.parse_one(formula, read=LineageDuckDB)
        for identifier in tree.find_all(exp.Identifier):
            identifier.set("this", identifier_key(identifier.name))
            identifier.set("quoted", False)
        return sql(tree)
    except sqlglot.errors.SqlglotError:
        return " ".join(formula.split())


def measure_key(formula: str) -> str:
    return f"measure {canonical(formula)}"


def relationship_key(dataset: str, columns: Mapping[str, str]) -> str:
    return f"relationship {dataset}({', '.join(f'{a}={b}' for a, b in sorted(columns.items()))})"


def grain_key(columns: Iterable[str]) -> str:
    return f"grain {', '.join(sorted(columns))}"


def dismissed(entry: Record) -> set[str]:
    """The suggestions someone dismissed, spelled as this release writes them."""
    return {
        measure_key(key.removeprefix("measure ")) if key.startswith("measure ") else key
        for key in entry.get("dismissed", [])
    }


def named(name: str) -> str:
    """An output's column name as the name of a definition."""
    text = re.sub(r"\W+", "_", name, flags=re.ASCII).strip("_")[:MAX_NAME_LENGTH]
    return text if measures.valid_name(text) else f"measure_{text}".rstrip("_")


class Flow:
    """What the analysis of a version tells about the columns before and after one output."""

    def __init__(
        self,
        outputs: Mapping[Output, Record],
        steps: Mapping[str, Record],
        source: Output,
        types: Mapping[str, str],
    ) -> None:
        self.outputs, self.steps, self.types = outputs, steps, types
        # Outputs that hold rows of the published one: their columns by its own names, and whether
        # they hold each of its rows once, provided that the tables joined on the way never repeat
        # one: how many there are by node.
        self.after: dict[Output, tuple[dict[str, str], bool, dict[str, int]]] = {
            source: ({name: name for name in types}, True, {})
        }
        self.aggregates: list[tuple[Output, bool, dict[str, int]]] = []
        for output, item in outputs.items():
            rows = item.get("rows")
            parent = (rows["node"], rows["port"]) if rows else None
            if output == source or rows is None or parent not in self.after:
                continue
            assert parent is not None
            names, every, joined = self.after[parent]
            every &= rows["every"]
            if rows["joined"]:
                joined = {**joined, output[0]: rows["joined"]}
            if rows["aggregated"]:
                self.aggregates.append((output, every, joined))
                continue
            carried = {
                column["name"]: names[ref["column"]]
                for column in item["columns"]
                if (ref := self._carried(column["id"], parent)) and ref["column"] in names
            }
            self.after[output] = carried, every, joined
        # The columns that each one of the output copies, up to its source.
        self.before: dict[Column, str] = {}
        for column in outputs.get(source, {}).get("columns", []):
            if column["name"] in types:
                for origin in self.origins(column["id"]):
                    self.before.setdefault(origin, column["name"])

    def _carried(self, identity: str, parent: Output) -> Record | None:
        step = self.steps.get(identity)
        if step is None or step["kind"] != "carried" or len(step["inputs"]) != 1:
            return None
        ref: Record = step["inputs"][0]
        return ref if (ref["node"], ref["port"]) == parent else None

    def origins(self, identity: str) -> list[Column]:
        """A column, then those it copies one after the other."""
        found: list[Column] = []
        step = self.steps.get(identity)
        while step and (at := (step["node"], step["port"], step["column"])) not in found:
            found.append(at)
            carried = step["kind"] == "carried" and len(step["inputs"]) == 1
            step = self.steps.get(step["inputs"][0]["id"]) if carried else None
        return found

    def measures(self) -> list[Record]:
        """The aggregates computed after the output on its columns alone, in the order of the flow."""
        result = []
        for output, every, joined in self.aggregates:
            rows = self.outputs[output]["rows"]
            names = self.after[rows["node"], rows["port"]][0]
            for column in self.outputs[output]["columns"]:
                step = self.steps[column["id"]]
                if step["kind"] == "computed" and (formula := self._formula(step, names)):
                    result.append(
                        {
                            "name": named(column["name"]),
                            "formula": formula,
                            "node": output[0],
                            "port": output[1],
                            "column": column["name"],
                            "every": every,
                            "joined": joined,
                        }
                    )
        return result

    def _formula(self, step: Record, names: Mapping[str, str]) -> str | None:
        """The expression of an aggregate on the names of the published columns."""
        rows = self.outputs[step["node"], step["port"]]["rows"]
        read = [*step["inputs"], *(ref for item in step["selection"] for ref in item["inputs"])]
        try:
            tree = sqlglot.parse_one(step["expression"] or "", read=LineageDuckDB)
        except sqlglot.errors.SqlglotError:
            return None
        for column in list(tree.find_all(exp.Column)):
            key = identifier_key(column.name)
            refs = {
                (ref["node"], ref["port"], ref["column"])
                for ref in read
                if identifier_key(ref["column"]) == key
            }
            if len(refs) != 1:
                return None
            node, port, name = refs.pop()
            if (node, port) != (rows["node"], rows["port"]) or name not in names:
                return None
            plain = measures.identifier(names[name])
            replacement = exp.column(exp.to_identifier(names[name], quoted=plain != names[name]))
            if column is tree:
                tree = replacement
            else:
                column.replace(replacement)
        formula = sql(tree)
        while formula.startswith("(") and isinstance(tree, exp.Paren):
            tree = tree.this
            formula = sql(tree)
        try:
            measured = measures.value_type(formula, self.types)
        except Problem:
            return None
        if measured is None or not measures.measurable(measured) or len(formula) > MAX_FORMULA_LENGTH:
            return None
        return formula

    def joins(self, targets: list[Target]) -> list[Record]:
        """Joins of the output's rows with another published dataset, before or after it."""
        result = []
        for output, item in self.outputs.items():
            rows = item.get("rows")
            if rows is None or not item["columns"]:
                continue
            parent = (rows["node"], rows["port"])
            conditions = {
                condition["expression"]: condition
                for column in item["columns"]
                for condition in self.steps[column["id"]]["selection"]
                if condition["kind"] == "join"
            }
            result += [
                {**found, "node": output[0]}
                for condition in conditions.values()
                if (found := self._relationship(condition, parent, targets))
            ]
        return result

    def _relationship(self, condition: Record, parent: Output, targets: list[Target]) -> Record | None:
        try:
            tree = sqlglot.parse_one(condition["expression"] or "", read=LineageDuckDB)
        except sqlglot.errors.SqlglotError:
            return None
        pairs: list[tuple[str, list[Column]]] = []
        for term in tree.flatten() if isinstance(tree, exp.And) else [tree]:
            term = term.unnest()
            sides = [term.left, term.right] if isinstance(term, exp.EQ) else []
            if len(sides) != 2 or not all(isinstance(side, exp.Column) for side in sides):
                return None
            compared = {identifier_key(side.name) for side in sides}
            refs = [ref for ref in condition["inputs"] if identifier_key(ref["column"]) in compared]
            own = [ref for ref in refs if (ref["node"], ref["port"]) == parent]
            other = [ref for ref in refs if (ref["node"], ref["port"]) != parent]
            if len(own) != 1 or len(other) != 1:
                return None
            at = (own[0]["node"], own[0]["port"], own[0]["column"])
            after = self.after.get(parent, ({}, False))[0]
            name = after.get(at[2]) or self.before.get(at)
            if name is None:
                return None
            pairs.append((name, self.origins(other[0]["id"])))
        for target in targets:
            columns = {
                name: next((column for node, port, column in origins if (node, port) == target.output), None)
                for name, origins in pairs
            }
            if len(columns) == len(pairs) and all(column in target.columns for column in columns.values()):
                return {"dataset": target.dataset, "dataset_name": target.name, "columns": columns}
        return None


def suggest(
    flow: Flow,
    entry: Record,
    targets: list[Target],
    describe: Callable[[str, str, str], str],
) -> Found:
    """The definitions of the flow that an output has neither declared nor dismissed."""
    result, ignored = Found(), dismissed(entry)
    taken = {identifier_key(m["name"]) for m in entry.get("measures", [])}
    ignored |= {measure_key(m["formula"]) for m in entry.get("measures", [])}
    ignored |= {relationship_key(r["dataset"], r["columns"]) for r in entry.get("relationships", [])}

    def free(name: str, names: set[str]) -> str:
        text, index = name, 2
        while identifier_key(text) in names:
            text, index = f"{name}_{index}", index + 1
        names.add(identifier_key(text))
        return text

    for found in flow.joins(targets):
        key = relationship_key(found["dataset"], found["columns"])
        if key not in ignored:
            ignored.add(key)
            result.relationships.append({"key": key, **found})
    candidates: list[Record] = [
        {**found, "description": describe(found["node"], found["port"], found["column"])}
        for found in flow.measures()
    ]
    # A column that points to one row of another dataset counts what that dataset holds.
    candidates += [
        {
            "name": named(relationship["name"]),
            "formula": f"COUNT(DISTINCT {measures.identifier(column)})",
            "relationship": relationship["name"],
            "column": column,
            "description": "",
        }
        for relationship in entry.get("relationships", [])
        for column in relationship["columns"]
        if len(relationship["columns"]) == 1 and column in flow.types
    ]
    for found in candidates:
        key = measure_key(found["formula"])
        if key not in ignored and len(result.measures) < MAX_MEASURES:
            ignored.add(key)
            suggestion = {k: v for k, v in found.items() if k not in ("every", "joined")}
            result.measures.append({"key": key, **suggestion, "name": free(found["name"], taken)})
    return result


def computed_alike(flow: Flow, entry: Record, targets: list[Target]) -> list[Record]:
    """The declared measures that an aggregate computes in the same way, on every row, by node."""
    declared = {canonical(m["formula"]): m["name"] for m in entry.get("measures", [])}
    # A declared relationship leads to one row at most: joining along it repeats none.
    relationships = {relationship_key(r["dataset"], r["columns"]) for r in entry.get("relationships", [])}
    joins = {(j["node"], relationship_key(j["dataset"], j["columns"])) for j in flow.joins(targets)}
    single = Counter(node for node, key in joins if key in relationships)
    result: dict[str, dict[str, None]] = {}
    for found in flow.measures():
        once = found["every"] and all(single[node] >= count for node, count in found["joined"].items())
        if once and (name := declared.get(canonical(found["formula"]))):
            result.setdefault(found["node"], {})[name] = None
    return [{"node": node, "measures": list(names)} for node, names in result.items()]


def joined_alike(flow: Flow, entry: Record, targets: list[Target]) -> dict[str, Any]:
    """The node that joins both datasets as a declared relationship does, by relationship."""
    nodes: dict[str, str] = {}
    for found in flow.joins(targets):
        nodes.setdefault(relationship_key(found["dataset"], found["columns"]), found["node"])
    return {
        relationship["name"]: nodes[key]
        for relationship in entry.get("relationships", [])
        if (key := relationship_key(relationship["dataset"], relationship["columns"])) in nodes
    }
