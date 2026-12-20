"""On-demand comparisons of retained branch results, without executing project code."""

import heapq
import json
from collections import Counter
from contextlib import ExitStack

from .bundle import files_to_bundle
from .comparison import compare_files
from .execution.results import schema_changes
from .execution.samples import reading
from .node_names import node_name
from .util import Problem, clean, jsonable, qi

MAX_ROWS = 50_000
# Rows of each kind of change shown as examples, so people see what a count stands for.
EXAMPLES = 3


def available_results(results, review, environment):
    """Outputs of the nodes whose processing the source branch changed since the common base.

    Only current, complete outputs from both local branches are comparable. Changes made on the
    destination meanwhile, labels and layout do not belong to the merge's data impact.
    """
    if not review["source_worktree"]:
        return []
    nodes = compare_files(review["base"], review["incoming"])["impact"]["direct"]
    bundle = files_to_bundle(review["incoming"])
    contexts = [results.pool.get(review[key], environment) for key in ("worktree", "source_worktree")]
    entries = []
    with ExitStack() as locks:
        for context in sorted(contexts, key=lambda value: value.worktree):
            locks.enter_context(context.lock)
        for node in nodes:
            before, after = (context.outputs.get(node, {}) for context in contexts)
            for port in sorted(before.keys() & after.keys()):
                old, new = before[port], after[port]
                if any(
                    value.status != "valid" or value.incomplete or value.partition for value in (old, new)
                ):
                    continue
                entries.append(
                    {
                        "node": node,
                        "name": node_name(bundle, node),
                        "port": port,
                        "before": old.public(),
                        "after": new.public(),
                        "columns": schema_changes(old.columns, new.columns, old.run),
                        "keys": [column["name"] for column in old.columns if column in new.columns],
                    }
                )
    return entries


def compare_result(results, review, environment, node, port, before, after, key=None):
    """Compare whole retained outputs. A unique non-null key separates updates from replacements."""
    entry = next(
        (
            value
            for value in available_results(results, review, environment)
            if value["node"] == node and value["port"] == port
        ),
        None,
    )
    if not entry or entry["before"]["id"] != before or entry["after"]["id"] != after:
        raise Problem("Results changed or are unavailable. Reload the data impact section.", 409)
    if key and key not in entry["keys"]:
        raise Problem("Choose a common column with the same type as the comparison key.", 422)
    if entry["columns"]["retyped"]:
        raise Problem(
            "Column types changed. Row comparison requires matching types; review the column changes.", 422
        )
    columns = entry["keys"]
    if not columns:
        raise Problem("These results have no common columns to compare.", 422)
    if max(entry[side]["count"] for side in ("before", "after")) > MAX_ROWS:
        raise Problem(
            f"Row comparison supports up to {MAX_ROWS:,} rows per result. Column changes are available.", 422
        )
    pairs = [
        results.find_dataset(review[side], environment, node, port)
        for side in ("worktree", "source_worktree")
    ]
    # Never label another generation as the result the user asked to compare. `reading` then
    # refuses generations replaced meanwhile.
    if [dataset.id for _, dataset in pairs] != [before, after]:
        raise Problem("Results changed. Reload the data impact section.", 409)
    encoded = []
    # Each encoded key's value, to show examples in the key's own order (2 before 10).
    order = {}
    with ExitStack() as reads:
        cursors = [reads.enter_context(reading(context, [dataset])) for context, dataset in pairs]
        for cursor, (_, dataset) in zip(cursors, pairs, strict=True):
            rows = cursor.execute(
                f"SELECT {', '.join(qi(column) for column in columns)} FROM {qi(dataset.table)} LIMIT {MAX_ROWS + 1}"
            ).fetchall()
            if len(rows) > MAX_ROWS:
                raise Problem("This result exceeds the row comparison limit.", 422)
            if key:
                index = columns.index(key)
                if any(row[index] is None for row in rows):
                    raise Problem(
                        "The comparison key contains null values. Choose a unique non-null key.", 422
                    )
                keyed = {encode(row[index]): row for row in rows}
                order.update((value, row[index]) for value, row in keyed.items())
                values = {value: encode(row) for value, row in keyed.items()}
                if len(values) != len(rows):
                    raise Problem("The comparison key contains duplicates. Choose a unique key.", 422)
            else:
                values = Counter(encode(row) for row in rows)
            encoded.append(values)
    old, new = encoded
    if key:
        added_keys, removed_keys = new.keys() - old.keys(), old.keys() - new.keys()
        changed_keys = [value for value in old.keys() & new.keys() if old[value] != new[value]]
        added, removed, modified = len(added_keys), len(removed_keys), len(changed_keys)
        examples = {
            "added": [new[value] for value in first(added_keys, order)],
            "removed": [old[value] for value in first(removed_keys, order)],
            "modified": [
                changed_row(old[value], new[value], columns) for value in first(changed_keys, order)
            ],
        }
    else:
        assert isinstance(old, Counter) and isinstance(new, Counter)
        gained, lost = new - old, old - new
        added, removed = sum(gained.values()), sum(lost.values())
        modified = None
        examples = {
            "added": heapq.nsmallest(EXAMPLES, gained),
            "removed": heapq.nsmallest(EXAMPLES, lost),
            "modified": [],
        }
    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "key": key,
        "before": before,
        "after": after,
        "columns": entry["columns"],
        "examples": {
            "columns": columns,
            **{
                kind: [decode(row) for row in rows] if kind != "modified" else rows
                for kind, rows in examples.items()
            },
        },
    }


def first(keys, order):
    """The first keys in their column's order, or in their text's for values without one."""
    try:
        return heapq.nsmallest(EXAMPLES, keys, key=order.__getitem__)
    except TypeError:
        return heapq.nsmallest(EXAMPLES, keys)


def decode(row):
    """An encoded row as values every client reads back exactly."""
    return clean(json.loads(row))


def changed_row(before, after, columns):
    old, new = decode(before), decode(after)
    return {
        "before": old,
        "after": new,
        "changed": [column for column, a, b in zip(columns, old, new, strict=True) if a != b],
    }


def encode(value):
    return json.dumps(jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
