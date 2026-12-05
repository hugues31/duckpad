"""Grouped steps: GROUP BY and aggregates outside windows.

The explained row's group selects candidate input rows. A single aggregate further
keeps the rows that determine its value: non-null arguments, FILTER selections and,
for MIN and MAX, the rows holding the extreme value.
"""

from sqlglot import exp

from ..materialize import outer_aggregates
from ..sql_groups import grouping_keys
from ..sqlast import has_grouping_sets
from . import builders as b
from .aggregate_rule import AggregateRule, family
from .coverage import Coverage
from .operands import trace_parts
from .step import Cells, Trace, Visitor, captured_keys


def grouped(tree, expressions):
    """The step's grouped rows, unordered and unpaginated, selecting other expressions."""
    query = b.without(tree, "order", "limit", "offset")
    query.set("expressions", expressions)
    return query


def one_where(relation, condition):
    """SELECT 1 from a relation where a condition holds, for EXISTS."""
    return exp.select(exp.Literal.number(1)).from_(relation, copy=False).where(condition, copy=False)


class AggregateVisitor(Visitor):
    kind = "aggregate"

    @staticmethod
    def accepts(step):
        return bool(step.tree.args.get("group")) or any(outer_aggregates(e) for e in step.expressions)

    def visit(self, step):
        group = step.tree.args.get("group")
        keys = grouping_keys(group)
        rows = step.base.copy()
        omitted = set()
        if group and has_grouping_sets(group):

            def lookup(name):
                return self.tracer.lookup(self.tracer.dataset.relation, name, self.tracer.row)

            captured = captured_keys(group, self.tracer.dataset.groups, lookup)
            omitted = {key for key, _, missing in captured if missing}
            rows.where(
                b.every(
                    b.same(key.copy(), self.tracer.recorded(name))
                    for key, name, missing in captured
                    if not missing
                ),
                copy=False,
            )
        elif keys:
            rows.where(self.group(step, keys), copy=False)

        aggregates = [a for a in outer_aggregates(step.target) if not a.find_ancestor(exp.Subquery)]
        if not aggregates:
            # A grouping expression is atomic. An active YEAR(d) still reads d
            # even on a subtotal where the separate key d has been rolled up.
            columns = [
                column
                for term in step.target.walk(prune=lambda e: e in keys)
                if term not in omitted and (term in keys or isinstance(term, exp.Column))
                for column in term.find_all(exp.Column)
            ]
            context = self.tracer.contributions(columns + step.conditions, rows)
            return Trace(self.tracer.contributions(columns, rows), context)
        if len(aggregates) > 1:
            # DISTINCT can collapse several groups with the same result but different
            # operand values. Ordinary aggregates still have exact eligible source cells.
            if (
                group
                and step.tree.args.get("distinct")
                and not self.tracer.dataset.groups
                and not any(family(a) in {"occurrence", "extreme", "mode", "quantile"} for a in aggregates)
            ):
                parts = trace_parts(self.tracer, step, (AggregateVisitor,))
                if parts:
                    return Trace.combine([part for _, _, part in parts])
            raise Coverage("The operands of this grouped calculation could not be separated.")
        aggregate = aggregates[0]
        if isinstance(aggregate, (exp.Grouping, exp.GroupingId)):
            return Trace(Cells(), Cells())

        context = self.tracer.contributions(step.columns + step.conditions, rows)
        if isinstance(aggregate, exp.Sum) and isinstance(aggregate.this, exp.Rand):
            # Draws have no source value cell. Identify each drawing occurrence
            # in selection context using its group key or a representative cell.
            columns = [c for key in keys for c in key.find_all(exp.Column)] or self.tracer.first_columns()
            context = self.tracer.contributions(columns + step.conditions, rows)
            return Trace(context if step.all_context else Cells(), context)
        if step.all_context:
            return Trace(context, context)
        witness = {}
        if step.target in step.expressions:
            witness = self.tracer.dataset.witnesses.get(str(step.expressions.index(step.target)), {})
        return AggregateRule(self.tracer).trace(
            aggregate,
            rows,
            context,
            stored=self.projected_value(step, aggregate),
            witness=witness.get("column") if witness.get("selector") else None,
            distinct_key=step.distinct_key,
        )

    def projected_value(self, step, aggregate):
        expression = aggregate
        while isinstance(expression.parent, (exp.WithinGroup, exp.Filter, exp.IgnoreNulls)):
            expression = expression.parent
        if expression in step.expressions:
            name = self.tracer.dataset.columns[step.expressions.index(expression)]["name"]
            return self.tracer.recorded(self.tracer.dataset.stored(name))
        return None

    def group(self, step, keys):
        """Rows of the explained row's group, from captured group values or matching output rows."""
        if self.tracer.dataset.groups:
            hidden = self.tracer.dataset.groups.values()
            return b.every(
                b.same(key.copy(), self.tracer.recorded(name)) for key, name in zip(keys, hidden, strict=True)
            )
        names = [f"_dp_group_{i}" for i in range(len(keys))]
        aliased = [key.as_(name, quoted=True) for key, name in zip(keys, names, strict=True)]
        projections = [*(p.copy() for p in step.projections), *aliased]
        groups = b.select_from(grouped(step.tree, projections), "matched_groups")
        groups.where(self.tracer.matches(step.names), copy=False)
        equal = b.every(
            b.same(key.copy(), b.column(name, "g")) for key, name in zip(keys, names, strict=True)
        )
        return b.exists(one_where(groups.subquery("g", copy=False), equal))
