"""What published datasets mean to those who question them, saved in semantics.json.

An output has measures (named aggregate formulas), relationships to other published datasets, the
columns that identify one of its rows, a default date, other names and notes for agents. Entries
are keyed like dataset documentation, by `node:port`, and change nothing that runs compute.

This module reads, checks and merges the file. `measures.py` reads formulas, and
`dataset_semantics.py` compares definitions with the columns of outputs and copies.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from . import json_document
from .identifiers import PORT
from .named_documents import KEY
from .project_files import SEMANTICS as DOCUMENT
from .reshape import identifier_key
from .types import Record
from .util import Problem

FILE = DOCUMENT.file
FIELDS = {"measures", "relationships", "grain", "date", "synonyms", "notes", "dismissed"}
MEASURE_FIELDS = {"name", "formula", "description", "format", "synonyms"}
RELATIONSHIP_FIELDS = {"name", "dataset", "columns"}
# frontend/src/semantics.ts mirrors these limits, so its forms never save what this module rejects.
MAX_NAME_LENGTH = 100
MAX_FORMULA_LENGTH = 2_000
MAX_TEXT_LENGTH = 4_000
NAME = re.compile(PORT, re.ASCII)
DATASET = re.compile(r"[a-z][a-z0-9_]*")
CURRENCY = re.compile(r"[A-Z]{3}")

read = DOCUMENT.read
write = DOCUMENT.write


def _text(value: Any, where: str, limit: int = MAX_TEXT_LENGTH, *, required: bool = False) -> None:
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise Problem(f"{FILE}: {where} must be a text of at most {limit:,} characters", 422)


def _words(value: Any, where: str) -> None:
    if not isinstance(value, list) or any(
        not isinstance(word, str) or not word.strip() or len(word) > MAX_NAME_LENGTH for word in value
    ):
        raise Problem(
            f"{FILE}: {where} must be a list of texts of 1 to {MAX_NAME_LENGTH} characters",
            422,
        )


def _named(entry: Record, section: str, key: str) -> list[Record]:
    """The entries of a section, each with a name that SQL can use as is."""
    entries = entry.get(section, [])
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise Problem(f"{FILE}: the {section} of {key} must be a list of objects", 422)
    names = set()
    for item in entries:
        name = item.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > MAX_NAME_LENGTH:
            raise Problem(
                f"{FILE}: each of the {section} of {key} needs a name of 1 to {MAX_NAME_LENGTH} letters, "
                "digits and underscores that starts with a letter or an underscore",
                422,
            )
        names.add(identifier_key(name))
    if len(names) != len(entries):
        raise Problem(f"{FILE}: the {section} of {key} need distinct names, whatever their case", 422)
    return entries


def _check(key: str, entry: Any) -> None:
    if not KEY.fullmatch(key):
        raise Problem(f"{FILE}: {key!r} must name a node output as node:port", 422)
    if not isinstance(entry, dict):
        raise Problem(f"{FILE}: {key} must be an object", 422)
    for measure in _named(entry, "measures", key):
        where = f"of measure {measure['name']} of {key}"
        _text(measure.get("formula"), f"the formula {where}", MAX_FORMULA_LENGTH, required=True)
        _text(measure.get("description", ""), f"the description {where}")
        _words(measure.get("synonyms", []), f"the synonyms {where}")
        style = measure.get("format", "number")
        if not isinstance(style, str) or not (style in ("number", "percent") or CURRENCY.fullmatch(style)):
            raise Problem(
                f"{FILE}: the format {where} must be number, percent or the code of a currency, such as EUR",
                422,
            )
    for relationship in _named(entry, "relationships", key):
        where = f"relationship {relationship['name']} of {key}"
        dataset, columns = relationship.get("dataset"), relationship.get("columns")
        if not isinstance(dataset, str) or not DATASET.fullmatch(dataset):
            raise Problem(f"{FILE}: {where} must name a published dataset by its identifier", 422)
        if (
            not isinstance(columns, dict)
            or not columns
            or not all(name and isinstance(other, str) and other for name, other in columns.items())
        ):
            raise Problem(f"{FILE}: {where} must match columns of both datasets", 422)
    grain = entry.get("grain", [])
    _words(grain, f"the grain of {key}")
    if len(set(grain)) != len(grain):
        raise Problem(f"{FILE}: the grain of {key} names each column once", 422)
    _text(entry.get("date", ""), f"the default date of {key}")
    _text(entry.get("notes", ""), f"the notes of {key}")
    _words(entry.get("synonyms", []), f"the synonyms of {key}")
    dismissed = entry.get("dismissed", [])
    if not isinstance(dismissed, list) or not all(isinstance(item, str) and item for item in dismissed):
        raise Problem(f"{FILE}: the dismissed suggestions of {key} must be a list of texts", 422)


def declarations(bundle: Record) -> dict[str, Record]:
    """The definitions of a bundle by output, or a Problem telling why semantics.json is invalid."""
    raw = DOCUMENT.declarations(bundle.get("semantics"))
    for key, entry in raw.items():
        _check(key, entry)
    return raw


def readable(bundle: Record | None) -> dict[str, Record]:
    """The definitions of a bundle, or none while the file is invalid."""
    try:
        return declarations(bundle) if bundle else {}
    except Problem:
        return {}


def problems(bundle: Record) -> list[Record]:
    """Why the file, or what a component starts its instances with, cannot be read."""
    result = DOCUMENT.problems(declarations, bundle)
    for name, definition in sorted(bundle["components"].items()):
        found = DOCUMENT.problems(declarations, definition)
        result += [{**problem, "file": f"components/{name}.json"} for problem in found]
    return result


def field_warnings(bundle: Record) -> list[Record]:
    """Unknown fields, which saves keep as written and this release ignores."""
    return [
        json_document.unknown_field(FILE, subject, field)
        for key, entry in sorted(readable(bundle).items())
        for subject, value, known in [
            (key, entry, FIELDS),
            *((f"measure {m['name']!r} of {key}", m, MEASURE_FIELDS) for m in entry.get("measures", [])),
            *(
                (f"relationship {r['name']!r} of {key}", r, RELATIONSHIP_FIELDS)
                for r in entry.get("relationships", [])
            ),
        ]
        for field in sorted(value.keys() - known)
    ]


# Outputs of component instances


def output_keys(bundle: Record, node: str, port: str) -> Iterator[str]:
    """The keys that can define an output, from its own to the one of the inner node computing it.

    Components keep the definitions of their nodes: those of `premium:report` can be written on
    `premium::rank:result`, which every instance of the component starts with.
    """
    yield f"{node}:{port}"
    graph, path = bundle["flow"], node.split("::")
    for step in path[:-1]:
        graph = _component(bundle, graph, step)
        if graph is None:
            return
    local, seen = path[-1], set()
    while (graph := _component(bundle, graph, local)) is not None and id(graph) not in seen:
        seen.add(id(graph))
        target = (graph.get("outputs") or {}).get(port)
        if not isinstance(target, dict) or not isinstance(target.get("node"), str):
            return
        local, port = target["node"], target.get("port", "")
        node = f"{node}::{local}"
        yield f"{node}:{port}"


def _component(bundle: Record, graph: Record, node: str) -> Record | None:
    found = next((n for n in graph.get("nodes", []) if n.get("id") == node), None)
    return bundle["components"].get(found["component"]) if found and found.get("component") else None


def defined(bundle: Record | None, node: str, port: str) -> tuple[str, Record]:
    """The key and the definitions of an output; its own key when nothing defines it yet."""
    own = f"{node}:{port}"
    entries = readable(bundle)
    if bundle is None or not entries:
        return own, {}
    return next(((key, entries[key]) for key in output_keys(bundle, node, port) if key in entries), (own, {}))


def of_component(bundle: Record, prefix: str) -> dict[str, Record]:
    """The definitions inside a component instance, `prefix`, keyed by the nodes of its component.

    Those of an output of the instance itself move to the node that computes it.
    """
    entries, result = readable(bundle), {}
    instance = prefix.removesuffix("::")
    for key, entry in entries.items():
        node, _, port = key.rpartition(":")
        if key.startswith(prefix):
            result[key[len(prefix) :]] = entry
        elif node == instance:
            inner = [other for other in output_keys(bundle, node, port) if other != key]
            if inner:
                result.setdefault(inner[0][len(prefix) :], entry)
    return result


# Merging and comparing

SETS = ("synonyms", "dismissed")
INDEXED = ("measures", "relationships", *SETS)


def by_name(value: Any) -> Record | None:
    """The document with its lists indexed, for a merge entry by entry, or None when it is invalid."""
    if not isinstance(value, dict):
        return None
    try:
        declarations({"semantics": value})
    except Problem:
        return None
    return {
        key: {
            **{field: item for field, item in entry.items() if field not in INDEXED},
            **{
                section: {item["name"]: item for item in entry.get(section, [])}
                for section in ("measures", "relationships")
            },
            # A word that one branch adds and one that the other removes never conflict.
            **{section: dict.fromkeys(entry.get(section, []), True) for section in SETS},
        }
        for key, entry in value.items()
    }


def empty() -> Record:
    """What an output without definitions starts a merge with."""
    return {section: {} for section in INDEXED}


def from_names(merged: Record, sides: list[Record]) -> Record:
    """The document again, its lists ordered as the current side, then the incoming and base sides."""
    result = {}
    for key, entry in merged.items():
        restored = {field: value for field, value in entry.items() if field not in INDEXED}
        for section in INDEXED:
            order = [
                item["name"] if isinstance(item, dict) else item
                for side in sides
                for item in side.get(key, {}).get(section, [])
            ]
            kept = entry.get(section, {})
            names = [name for name in dict.fromkeys([*order, *kept]) if name in kept]
            if names:
                restored[section] = names if section in SETS else [kept[name] for name in names]
        if restored:
            result[key] = restored
    return result


def entities(value: Any) -> list[tuple[str, str, str, Any]] | None:
    """`(kind, id, name, value)` of each definition for a comparison, or None when invalid."""
    indexed = by_name(value)
    if indexed is None:
        return None
    result: list[tuple[str, str, str, Any]] = []
    for key, entry in sorted(indexed.items()):
        for kind, section in (("measure", "measures"), ("relationship", "relationships")):
            result += [
                (kind, f"{kind}/{key}/{name}", f"{name} {kind} of {key}", item)
                for name, item in entry[section].items()
            ]
        rest = {field: item for field, item in entry.items() if field not in ("measures", "relationships")}
        rest = {field: list(item) if field in SETS else item for field, item in rest.items() if item}
        if rest:
            result.append(("semantics", f"semantics/{key}", f"Semantics of {key}", rest))
    return result
