"""Explain a discarded occurrence using predicates over the retained inputs."""

from sqlglot import exp

from ..sqlast import is_volatile, sql
from . import builders as b
from .coverage import Coverage


def columns(expression):
    return list(dict.fromkeys(expression.find_all(exp.Column)))


def cells(matcher, query, expressions, params=None):
    """One actual comparison tuple. A null-extended side has no input cell."""
    fields = list(dict.fromkeys(c for expression in expressions for c in columns(expression)))
    aliases = list(dict.fromkeys(c.table for c in fields if c.table in matcher.sources))
    if not aliases:
        return []
    record = matcher.cursor.execute(
        sql(b.project(query, [b.rowid(a) for a in aliases]).limit(1)), params
    ).fetchone()
    if record is None:
        return []
    return cell_refs(matcher, fields, dict(zip(aliases, record, strict=True)))


def cell_refs(matcher, fields, identities):
    return [
        {
            "dataset": data.id,
            "node": data.node,
            "port": data.port,
            "row": identities[field.table],
            "column": matcher.original_column(data, field.name),
        }
        for field in fields
        if (data := matcher.sources.get(field.table)) and identities.get(field.table) is not None
    ]


def reason(condition, detail, evidence):
    return {
        "kind": "rejection",
        "condition": condition,
        "evaluated": detail,
        "result": False,
        "cells": evidence,
    }


def exists(matcher, query):
    return matcher.cursor.execute(sql(b.project(query, [b.value(1)]).limit(1))).fetchone() is not None


def key_term(term):
    return isinstance(term, (exp.EQ, exp.NullSafeEQ)) and all(
        columns(side) for side in (term.this, term.expression)
    )


def single_join_failure(matcher, alias, pinned, other, join):
    """Count eligible keys and residual matches in one filtered comparison scan."""
    pred = join.args["on"]
    terms = list(pred.flatten()) if isinstance(pred, exp.And) else [pred]
    keys = [
        t
        for t in terms
        if key_term(t)
        and all(
            {c.table for c in columns(side)} in ({alias}, {other.alias_or_name})
            for side in (t.this, t.expression)
        )
        and {c.table for c in columns(t)} == {alias, other.alias_or_name}
    ]
    residual = [t for t in terms if t not in keys]
    key = b.every(t.copy() for t in keys)
    remaining = b.every(t.copy() for t in residual)
    other_name = other.alias_or_name
    fields = columns(pred)
    local = [c for c in fields if c.table == alias]
    # Keep nested values, collations, and nanosecond timestamps in DuckDB.
    # Integral keys round-trip exactly and bind as constants for zone-map pruning.
    params, literals = {}, {}
    if local:
        stmt = matcher.cursor.execute(sql(b.project(pinned, local)))
        for i, (col, value, desc) in enumerate(zip(local, stmt.fetchone(), stmt.description, strict=True)):
            if str(desc[1]) in {"INTEGER", "BIGINT", "SMALLINT", "TINYINT"}:
                name = f"p{i}"
                params[name] = value
                bound = exp.Cast(this=exp.Placeholder(this=name), to=exp.DataType.build(str(desc[1])))
            else:
                bound = b.project(pinned, [col.copy()]).subquery()
            literals[sql(col)] = bound

    def bind(expr):
        return sql(expr.transform(lambda e: literals[sql(e)].copy() if sql(e) in literals else e))

    sample = f"first({sql(b.rowid(other_name))})" if other_name in matcher.sources else "NULL"
    if keys:
        statement = f"SELECT count(*), count(*) FILTER (WHERE {bind(remaining)}), {sample} FROM {sql(other)} WHERE {bind(key)}"
        key_count, matched, sample_row = matcher.cursor.execute(statement, params).fetchone()
    else:
        statement = f"SELECT count(*), {sample} FROM {sql(other)} WHERE {bind(pred)}"
        matched, sample_row = matcher.cursor.execute(statement, params).fetchone()
        key_count = 0
    evidence = cell_refs(matcher, fields, {alias: matcher.row, other_name: sample_row})
    if matched:
        if join.args.get("method") != "ASOF" or alias != join.this.alias_or_name:
            return []
        return [
            reason(
                f"ASOF JOIN ON {matcher.display(pred)}",
                "The comparison admits this occurrence, but no retained ASOF pair selected it.",
                cell_refs(matcher, fields, {alias: matcher.row}),
            )
        ]
    failed = pred
    if keys:
        failed = remaining if key_count else key
    condition = matcher.display(failed)
    if keys and key_count and residual:
        noun = "row" if key_count == 1 else "rows"
        detail = f"{key_count} matching comparison {noun}. None satisfies {condition}."
    else:
        detail = f"No comparison row satisfies {condition}."
    if isinstance(other, exp.Values):
        detail += f" Compared with {sql(other)}."
    return [reason(f"ON {condition}", detail, evidence)]


def join_failures(matcher, alias):
    """Follow join predicates outwards from one pinned role, including both roles of a self-join."""
    joins = matcher.tree.args["joins"]
    relations = {r.alias_or_name: r for r in [matcher.tree.args["from_"].this, *(j.this for j in joins)]}
    pinned = exp.select("*").from_(relations[alias]).where(b.rowid(alias).eq(matcher.row))
    paths = {alias: pinned}
    failures = []
    remaining = list(joins)
    if len(joins) == 1 and joins[0].args.get("on") is not None:
        other = next(r for name, r in relations.items() if name != alias)
        failures.extend(single_join_failure(matcher, alias, pinned, other, joins[0]))
        remaining.clear()
    if any(join.side or join.method or join.kind not in ("", "INNER") for join in remaining):
        raise Coverage("This chain needs the retained occurrences of its intermediate joins.")
    while remaining:
        for join in remaining.copy():
            predicate = join.args.get("on")
            if predicate is None:
                raise Coverage("The join has no explicit comparison predicate.")
            right = join.this.alias_or_name
            others = {c.table for c in columns(predicate)} - {right}
            if len(others) != 1:
                raise Coverage("This join needs a comparison across multiple input roles.")
            left = others.pop()
            if left in paths:
                anchor, other = left, right
            elif right in paths:
                anchor, other = right, left
            else:
                continue
            remaining.remove(join)
            path = paths[anchor]
            pairs = path.join(relations[other], on=predicate)
            if exists(matcher, pairs):
                paths[other] = pairs
                continue
            terms = list(predicate.flatten()) if isinstance(predicate, exp.And) else [predicate]
            keys = [term for term in terms if key_term(term)]
            probe = path.join(relations[other], on=b.every(k.copy() for k in keys))
            matched_keys = keys and len(keys) < len(terms) and exists(matcher, probe)
            failed_terms = terms
            if keys:
                failed_terms = [t for t in terms if t not in keys] if matched_keys else keys
            failed = b.every(t.copy() for t in failed_terms)
            evidence = probe if matched_keys else path
            available = [c for c in columns(predicate) if matched_keys or c.table != other]
            condition = f"ON {matcher.display(failed)}"
            detail = f"No comparison row satisfies {matcher.display(failed)}"
            if matched_keys:
                detail = f"Rows matching {matcher.display(b.every(k.copy() for k in keys))} all fail {matcher.display(failed)}"
            failures.append(reason(condition, detail, cells(matcher, evidence, available)))
        if remaining and not any(any(c.table in paths for c in columns(j.args["on"])) for j in remaining):
            break
    where = matcher.tree.args.get("where")
    if (
        where
        and all(c.table == alias for c in columns(where.this))
        and not exists(matcher, pinned.where(where.this))
    ):
        evaluation = matcher.predicate(where.this, pinned, "where")
        failures.append(
            reason(
                f"WHERE {evaluation['condition']}",
                f"WHERE {evaluation['evaluated']} yields {evaluation['result']}",
                cells(matcher, pinned, [where.this]),
            )
        )
    return failures


def sentence(text):
    return text if text.endswith(".") else f"{text}."


def combine(reasons):
    if not reasons:
        raise Coverage("No individual clause accounts for the missing occurrence.")
    evidence = []
    for item in reasons:
        for cell in item.get("cells", []):
            if cell not in evidence:
                evidence.append(cell)
    return reason(
        " · ".join(dict.fromkeys(r["condition"] for r in reasons)),
        " ".join(dict.fromkeys(sentence(r["evaluated"]) for r in reasons)),
        evidence,
    )


def page_reason(matcher, selected):
    tree = matcher.tree
    page = " ".join(matcher.display(tree.args[k]) for k in ("limit", "offset") if tree.args.get(k))
    order = matcher.display(tree.args["order"])
    projections = {e.alias_or_name: e.unalias() for e in tree.expressions}
    args, fields, modifiers = [], [], []
    for ordered in tree.args["order"].expressions:
        field = ordered.this
        if isinstance(field, exp.Column) and not field.table:
            field = projections.get(field.name, field)
        if is_volatile(field):
            return reason(page, f"The occurrence is outside {page} in the original volatile ordering.", [])
        if field.find(exp.Window, exp.Subquery, exp.Var) or field.is_int:
            # The stored page witnesses membership even when the ordering uses
            # a projection (such as a window) that cannot be replayed per row.
            return reason(page, f"The eligible occurrence is outside {page}.", [])
        fields.append(field)
        direction = "DESC" if ordered.args.get("desc") else "ASC"
        nulls = "FIRST" if ordered.args.get("nulls_first") else "LAST"
        modifiers.append(f"{direction} NULLS {nulls}")
        args.extend([field.copy(), b.value(modifiers[-1])])
    sort_key = exp.Anonymous(this="create_sort_key", expressions=args)
    eligible = b.without(tree, "order", "limit", "offset")
    group = tree.args.get("group")
    evidence = list(fields)
    if group:
        keys = group.expressions
        if not keys or group.args.get("grouping_sets") or group.args.get("cube") or group.args.get("rollup"):
            raise Coverage("The cutoff needs a rank for each grouping set.")
        # Restrict the input to the selected group(s) before evaluating their aggregates.
        members = b.project(selected, [k.copy().as_(f"k{i}") for i, k in enumerate(keys)])
        tests = b.every(b.same(k.copy(), b.column(f"k{i}", "m")) for i, k in enumerate(keys))
        candidates = eligible.where(b.exists(exp.select("1").from_(members.subquery("m")).where(tests)))
        evidence = keys + fields
    else:
        candidates = selected
    # Binary sort keys ignore a declared collation: strings keep their own comparison.
    described = matcher.cursor.execute(sql(b.project(eligible, [f.copy() for f in fields]).limit(0)))
    text = [str(d[1]) == "VARCHAR" for d in described.description]
    keys = [
        (
            f.copy() if is_text else exp.Anonymous(this="create_sort_key", expressions=[f.copy(), b.value(m)])
        ).as_(f"k{i}")
        for i, (f, m, is_text) in enumerate(zip(fields, modifiers, text, strict=True))
    ]
    all_rows = sql(b.project(eligible, keys))
    candidate_rows = sql(b.project(candidates, [sort_key.as_("key"), *keys]))
    ordering, before, same = [], [], []
    for i, (modifier, is_text) in enumerate(zip(modifiers, text, strict=True)):
        a, t = f"a.k{i}", f"t.k{i}"
        same.append(f"{a} IS NOT DISTINCT FROM {t}")
        if is_text:
            ordering.append(f"k{i} {modifier}")
            nulls = (
                f"{a} IS NULL AND {t} IS NOT NULL"
                if modifier.endswith("FIRST")
                else f"{t} IS NULL AND {a} IS NOT NULL"
            )
            before.append(f"({a} {'>' if modifier.startswith('DESC') else '<'} {t} OR ({nulls}))")
        else:
            ordering.append(f"k{i}")
            before.append(f"{a} < {t}")
    precedes = " OR ".join(f"({' AND '.join([*same[:i], test])})" for i, test in enumerate(before))
    # Count strictly preceding rows. Tied peers have a rank range. Only the
    # stored witnesses can say which peer DuckDB actually kept at the boundary.
    first, last, earliest = matcher.cursor.execute(
        f"WITH target AS (SELECT * FROM ({candidate_rows}) c ORDER BY {', '.join(ordering)} LIMIT 1) "
        f"SELECT 1 + count(*) FILTER (WHERE {precedes}), "
        f"count(*) FILTER (WHERE {precedes} OR ({' AND '.join(same)})), first(t.key) "
        f"FROM ({all_rows}) a, target t"
    ).fetchone()
    if earliest is None:
        raise Coverage("The selected occurrence has no eligible ordering key.")
    # Link only operands of the ordering key whose rank we just measured.
    at_boundary = sort_key.copy().eq(exp.Placeholder())
    if group:
        groups = b.project(
            candidates.having(at_boundary), [k.copy().as_(f"k{i}") for i, k in enumerate(group.expressions)]
        )
        same_group = b.every(
            b.same(k.copy(), b.column(f"k{i}", "m")) for i, k in enumerate(group.expressions)
        )
        selected = selected.where(b.exists(exp.select("1").from_(groups.subquery("m")).where(same_group)))
    else:
        selected = selected.where(at_boundary)
    proof = cells(matcher, selected, evidence, [earliest])
    # Projected ordering values on the retained page are themselves explorable
    # cells, including an aggregate whose raw operands span an entire group.
    output_fields = [
        c["name"]
        for c, e in zip(matcher.data.columns, tree.expressions, strict=False)
        if e.unalias() in fields
        and e.alias_or_name == c["name"]
        and len(tree.expressions) == len(matcher.data.columns)
    ]
    if output_fields:
        boundary_row = matcher.cursor.execute(
            sql(exp.select(exp.Max(this=b.rowid())).from_(b.table(matcher.data.relation)))
        ).fetchone()[0]
        if boundary_row is not None:
            proof.extend(
                {
                    "dataset": matcher.data.id,
                    "node": matcher.data.node,
                    "port": matcher.data.port,
                    "row": boundary_row,
                    "column": name,
                }
                for name in output_fields
            )
    rank = str(first) if first == last else f"{first} to {last}"
    return reason(
        page,
        f"The first eligible key under {order} occupies rank {rank}. The occurrence is outside {page}.",
        proof,
    )
