"""Independent operands of mixed scalar, aggregate and window expressions."""

from dataclasses import replace

from sqlglot import exp

from ..materialize import outer_aggregates
from ..sql_groups import grouping_keys, grouping_mask
from ..sqlast import has_grouping_sets, sql
from . import builders as b
from .coverage import Coverage
from .step import cell_columns


def parts(target, keys=()):
    """Aggregates, windows and scalar terms of a mixed expression; a GROUP BY key stays whole."""
    result = []

    def collect(node):
        # A scalar subquery reads other relations: it is not an operand of this row.
        if isinstance(node, (exp.Subquery, exp.Query)):
            return
        if (
            isinstance(node, (exp.Window, exp.AggFunc, exp.WithinGroup, exp.Column))
            or (isinstance(node, exp.IgnoreNulls) and isinstance(node.this, exp.AggFunc))
            or (isinstance(node, exp.Filter) and node.find(exp.AggFunc))
            or node in keys
        ):
            if node not in result:
                result.append(node)
            return
        for child in node.iter_expressions():
            collect(child)

    collect(target)
    # A direct aggregate already has its own contribution page.
    if not any(p.find(exp.AggFunc, exp.Window) for p in result) or result == [target]:
        return []
    return result


def trace_parts(tracer, step, visitors, operand=None):
    """Trace each operand; a chosen distinct value applies only to the requested operand."""
    group = step.tree.args.get("group")
    result = []
    for index, expression in enumerate(parts(step.target, grouping_keys(group))):
        columns, conditions = cell_columns(tracer, step.tree, expression)
        part = replace(step, target=expression, columns=columns, conditions=conditions)
        if operand is not None and str(index) != operand:
            part = replace(part, distinct_key=...)
        visitor = next(visitor for visitor in visitors if visitor.accepts(part))
        result.append((str(index), expression, visitor(tracer).visit(part)))
    return result


def values(tracer, step, expressions):
    """Evaluate operands over the exact captured row/group, never over just one page."""
    names = [f"_dp_operand_{i}" for i in range(len(expressions))]
    extra = [e.as_(name, quoted=True) for e, name in zip(expressions, names, strict=True)]
    group = step.tree.args.get("group")
    aggregated = not group and any(outer_aggregates(e) for e in step.expressions)
    conditions = []
    # Output values identify the explained row only when nothing captured does: comparing
    # them evaluates every column of the step, however few the operands read.
    compared = not aggregated
    if group and tracer.dataset.groups:
        # Captured group values select one group, and so one output row.
        compared = False
        keys = grouping_keys(group)
        if keys and has_grouping_sets(group):
            keys.append(grouping_mask(keys))
        for index, (key, stored) in enumerate(zip(keys, tracer.dataset.groups.values(), strict=True)):
            name = f"_dp_key_{index}"
            extra.append(key.as_(name, quoted=True))
            conditions.append(b.same(b.column(name), tracer.recorded(stored)))
    elif not group and not aggregated:
        row_names = {alias: f"_dp_row_{i}" for i, alias in enumerate(tracer.sources)}
        extra.extend(b.rowid(alias).as_(name, quoted=True) for alias, name in row_names.items())
        conditions.extend(tracer.witnesses(row_names))
        compared = not tracer.identified(step)
    # DuckDB drops the windows a query does not use, and the sort of one window orders the
    # rows another adds up: a floating-point sum then differs from the run's. Comparing
    # every output keeps all the windows of the step, as the run evaluated them.
    compared = compared or any(p.find(exp.Window) for p in step.projections)
    # Without GROUP BY, aggregates yield a single row.
    query = b.without(step.tree, "order", "limit", "offset")
    query.set("expressions", [*(step.projections if compared else ()), *extra])
    if compared:
        query = tracer.pinned(query, step.names, "operands", conditions)
    else:
        query = b.select_from(query, "operands").where(b.every(conditions), copy=False)
    query = b.select_from(query, "pinned", *(b.column(name) for name in names))
    query.distinct(copy=False).limit(2, copy=False)
    rows = tracer.cursor.execute(sql(query)).fetchall()
    if len(rows) != 1:
        raise Coverage("The captured row does not uniquely identify the operands of this expression.")
    return rows[0]
