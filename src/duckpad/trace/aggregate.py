"""Grouped steps: GROUP BY and aggregates outside windows.

The explained row's group selects candidate input rows. A single aggregate further
keeps the rows that determine its value: non-null arguments, FILTER selections and,
for MIN and MAX, the rows holding the extreme value.
"""

from sqlglot import exp

from ..materialize import outer_aggregates
from ..sql_groups import PAIRED, grouping_keys
from ..sqlast import has_grouping_sets
from ..util import uid
from . import builders as b
from .coverage import Ambiguous, Coverage
from .operands import trace_parts
from .step import Cells, Trace, Visitor, captured_keys, distinct_match, distinct_values

EXTREMA = (exp.Min, exp.Max)


def selects_occurrence(aggregate):
    return isinstance(aggregate, (exp.First, exp.Last, exp.AnyValue, exp.ArgMin, exp.ArgMax)) or (
        isinstance(aggregate, exp.AnonymousAggFunc)
        and aggregate.name.lower()
        in {"arbitrary", "arg_min_null", "arg_max_null", "arg_min_nulls_last", "arg_max_nulls_last"}
    )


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
                and not any(selects_occurrence(a) or isinstance(a, (*EXTREMA, exp.Mode)) for a in aggregates)
            ):
                parts = trace_parts(self.tracer, step, (AggregateVisitor,))
                if parts:
                    return Trace.combine([part for _, _, part in parts])
            raise Coverage("The operands of this grouped calculation could not be separated.")
        aggregate = aggregates[0]
        if isinstance(aggregate, (exp.Grouping, exp.GroupingId)):
            return Trace(Cells(), Cells())

        args = list(aggregate.iter_expressions())
        within = aggregate.parent if isinstance(aggregate.parent, exp.WithinGroup) else None
        if within:
            order_key = within.expression.expressions[0].this
            args.insert(0, order_key)
        order = next((arg for arg in args if isinstance(arg, exp.Order)), None)
        args = [arg.this if isinstance(arg, exp.Order) else arg for arg in args]
        distinct = bool(args and isinstance(args[0], exp.Distinct))
        if distinct:
            args = [*args[0].expressions, *args[1:]]
        argument = args[0] if args else None
        name = aggregate.name.lower() if isinstance(aggregate, exp.AnonymousAggFunc) else aggregate.key
        selector = selects_occurrence(aggregate)
        top_n = (
            args[-1]
            if (selector and len(args) == 3) or (isinstance(aggregate, EXTREMA) and len(args) == 2)
            else None
        )
        value_args = args[:1] if selector or top_n else args
        columns = [c for arg in value_args for c in arg.find_all(exp.Column)]
        if isinstance(aggregate, exp.Count) and (not args or isinstance(argument, exp.Star)):
            columns = self.tracer.first_columns()
        context = self.tracer.contributions(step.columns + step.conditions, rows)
        if step.all_context:
            return Trace(context, context)
        filtered = aggregate.find_ancestor(exp.Filter)
        if filtered:
            rows.where(filtered.expression.this.copy(), copy=False)
        if name == "reservoir_quantile" and argument is not None:
            sample_size = args[2] if len(args) > 2 else exp.Literal.number(8192)
            if isinstance(sample_size, exp.Literal) and sample_size.is_int:
                capacity = int(sample_size.this)
                eligible = rows.where(b.not_null(argument.copy()))
                if self.tracer.count(b.project(eligible, [b.value(1)]).limit(capacity + 1)) <= capacity:
                    return Trace(self.tracer.contributions(columns, eligible), context)
        if name in {"reservoir_quantile", "lttb"}:
            raise Ambiguous(f"{name.upper()} needs the selected input occurrences from execution.")
        if (selector or top_n) and step.target in step.expressions:
            witness = self.tracer.dataset.witnesses.get(str(step.expressions.index(step.target)), {})
            if witness.get("selector"):
                alias = next(iter(self.tracer.sources))
                rows.where(b.rowid(alias).eq(self.tracer.recorded(witness["column"])), copy=False)
                return Trace(self.tracer.contributions(columns, rows), context)
        if selector or top_n:
            if top_n and (distinct or not isinstance(top_n, exp.Literal) or not top_n.is_int):
                raise Coverage("Top-N lineage needs a fixed count and the original ranked occurrences.")
            return self.selected(step, aggregate, name, args, order, columns, rows, context, top_n)
        if argument is not None and not isinstance(argument, exp.Star):
            if not isinstance(aggregate, exp.ArrayAgg):
                required = args[:2] if name in PAIRED else args[:1]
                rows.where(*(b.not_null(arg.copy()) for arg in required), copy=False)
            if isinstance(aggregate, exp.CountIf):
                rows.where(argument.copy(), copy=False)
            if isinstance(aggregate, EXTREMA):
                extreme = b.project(rows, [type(aggregate)(this=argument.copy())]).subquery()
                rows.where(b.same(argument.copy(), extreme), copy=False)
        if isinstance(aggregate, exp.Mode) and argument is not None:
            if (stored := self.projected_value(step, aggregate)) is None:
                raise Coverage("Project MODE separately to identify the selected value when frequencies tie.")
            rows.where(b.same(argument.copy(), stored), copy=False)
        groups = None
        if distinct and isinstance(aggregate, exp.Count) and argument is not None:
            groups = distinct_values(rows, argument)
            if step.distinct_key is not ...:
                rows.where(distinct_match(rows, argument, step.distinct_key), copy=False)
        return Trace(self.tracer.contributions(columns, rows), context, groups)

    def projected_value(self, step, aggregate):
        expression = aggregate
        while isinstance(expression.parent, (exp.WithinGroup, exp.Filter, exp.IgnoreNulls)):
            expression = expression.parent
        if expression in step.expressions:
            name = self.tracer.dataset.columns[step.expressions.index(expression)]["name"]
            return self.tracer.recorded(self.tracer.dataset.stored(name))
        return None

    def selected(self, step, aggregate, name, args, order, columns, rows, context, top_n):
        """Rank eligible rows. A tie across the selection boundary needs occurrence evidence."""
        argument = args[0]
        ordering = [e.copy() for e in order.expressions] if order else []
        if isinstance(aggregate, EXTREMA) or len(args) >= 2:
            key = argument if isinstance(aggregate, EXTREMA) else args[1]
            if not name.endswith("_nulls_last"):
                rows.where(b.not_null(key.copy()), copy=False)
            ordering.insert(0, exp.Ordered(this=key.copy(), desc="max" in name, nulls_first=False))
        if isinstance(aggregate, (exp.AnyValue, exp.ArgMax, exp.ArgMin)):
            rows.where(b.not_null(argument.copy()), copy=False)
        if isinstance(aggregate, exp.Last):
            for item in ordering:
                item.set("desc", not item.args.get("desc"))
                item.set("nulls_first", not item.args.get("nulls_first"))
        row_names = {alias: f"_dp_row_{i}" for i, alias in enumerate(self.tracer.sources)}
        value = "_dp_selected_value"
        matched = b.project(rows, [argument.as_(value), *(b.rowid(a).as_(n) for a, n in row_names.items())])
        # ORDER BY ... LIMIT runs DuckDB's one-pass top-N. A window over every eligible
        # row would sort them all; only the first rows and their peers decide the result.
        keys = [f"_dp_order_{i}" for i in range(len(ordering))]
        ranked = []
        for item, key in zip(ordering, keys, strict=True):
            outer = item.copy()
            outer.set("this", b.column(key))
            ranked.append(outer)
        if top_n:
            # Ranking the N + 1 first rows shows whether a tie straddles the cutoff.
            first = b.project(
                rows,
                [
                    *(e.copy() for e in matched.expressions),
                    *(o.this.copy().as_(k) for o, k in zip(ordering, keys, strict=True)),
                ],
            )
            first = first.order_by(*(o.copy() for o in ordering), copy=False).limit(
                int(top_n.this) + 1, copy=False
            )
            rank = exp.Window(this=exp.Rank(), order=exp.Order(expressions=ranked))
            peers = exp.Window(this=exp.Count(this=exp.Star()), partition_by=[b.column(k) for k in keys])
            matched = b.select_from(first, "top", exp.Star(), rank.as_("position"), peers.as_("peers"))
            matched = b.select_from(matched, "ranked").where(b.column("position") <= top_n.copy())
            cutoff = matched.where(b.column("position") + b.column("peers") - 1 > top_n.copy()).limit(1)
            if self.tracer.count(cutoff):
                stored = self.projected_value(step, aggregate)
                matched = self.top_n_members(rows, argument, ordering, row_names, stored)
        else:
            if ordering:
                # The peers of the first row are the rows a DENSE_RANK() = 1 would keep.
                first = b.project(rows, [o.this.copy().as_(k) for o, k in zip(ordering, keys, strict=True)])
                first = first.order_by(*(o.copy() for o in ordering), copy=False).limit(1, copy=False)
                first_alias = uid("_dp_first_")
                matched = matched.join(first.subquery(first_alias, copy=False), join_type="cross", copy=False)
                matched.where(
                    *(
                        b.same(o.this.copy(), b.column(k, first_alias))
                        for o, k in zip(ordering, keys, strict=True)
                    ),
                    copy=False,
                )
            matched = b.select_from(matched, "candidates")
            if (stored := self.projected_value(step, aggregate)) is not None:
                matched.where(b.same(b.column(value), stored), copy=False)
            if self.tracer.count(matched.limit(2)) > 1:
                raise Ambiguous(
                    "Several input occurrences could supply this aggregate value. Add a unique aggregate ORDER BY key."
                )
        return Trace(self.tracer.from_matched(columns, matched, row_names), context)

    def top_n_members(self, rows, argument, ordering, row_names, stored):
        """For each returned value, did the stored list take every peer at its boundary?"""
        warning = "Tied input occurrences straddle the top-N cutoff. Add a unique aggregate ORDER BY key."
        if stored is None:
            raise Ambiguous(warning)
        value, taken = "_dp_value", "_dp_taken"
        elements = exp.select(exp.Unnest(expressions=[stored]).as_(value))
        counts = b.select_from(elements, "elements", b.column(value), exp.Count(this=exp.Star()).as_(taken))
        counts.group_by(b.column(value), copy=False)
        chosen = uid("_dp_chosen_")
        candidates = rows.join(counts.subquery(chosen), on=b.same(argument.copy(), b.column(value, chosen)))
        # Within each returned value, the stored count consumes a prefix of its ranking.
        # A partial peer group is the only case in which those identities cannot be recovered.
        rank = exp.Window(
            this=exp.Rank(), partition_by=[argument.copy()], order=exp.Order(expressions=ordering)
        )
        peers = exp.Window(
            this=exp.Count(this=exp.Star()),
            partition_by=[argument.copy(), *(o.this.copy() for o in ordering)],
        )
        ranked = b.project(
            candidates,
            [
                *(b.rowid(a).as_(n) for a, n in row_names.items()),
                b.column(taken, chosen),
                rank.as_("position"),
                peers.as_("peers"),
            ],
        )
        selected = b.select_from(ranked, "ranked").where(b.column("position") <= b.column(taken))
        if self.tracer.count(
            selected.where(b.column("position") + b.column("peers") - 1 > b.column(taken)).limit(1)
        ):
            raise Ambiguous(warning)
        return selected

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
