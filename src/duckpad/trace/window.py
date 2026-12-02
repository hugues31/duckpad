"""Explain windows over the selected occurrence's partition of the joined inputs."""

from sqlglot import exp

from ..sql_windows import NAVIGATION, RANKING, navigation, simple_navigation
from ..sqlast import sql
from . import builders as b
from .coverage import Ambiguous, Coverage, OutsideCellLineage
from .step import Cells, Trace, Visitor, distinct_match, distinct_values

AGGREGATES = (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Count)


def current_rows(tracer, step):
    if len(tracer.sources) == 1:
        alias, source = next(iter(tracer.sources.items()))
        if source.table in tracer.grouped_keys:
            return step.base.where(
                *(
                    b.same(b.column(key, alias), tracer.recorded(hidden))
                    for key, hidden in tracer.grouped_keys[source.table]
                )
            )
    witnesses = tracer.dataset.witnesses
    if tracer.sources and not any(alias in witnesses for alias in tracer.sources):
        return unique_occurrence(tracer, step)
    if not tracer.sources or not all(
        witnesses.get(alias, {}).get("dataset") == data.id for alias, data in tracer.sources.items()
    ):
        raise OutsideCellLineage(
            "This window result has no captured input occurrence. Run the node again to trace it."
        )
    conditions = [
        b.same(
            b.rowid(alias),
            b.value(
                tracer.lookup(tracer.dataset.relation, tracer.dataset.witnesses[alias]["column"], tracer.row)
            ),
        )
        for alias in tracer.sources
    ]
    return step.base.where(*conditions)


def unique_occurrence(tracer, step):
    """Without witnesses (composed steps, older results), the values must identify one occurrence."""
    names = {alias: f"_dp_current_{i}" for i, alias in enumerate(tracer.sources)}
    identities = [b.rowid(alias).as_(name, quoted=True) for alias, name in names.items()]
    matched = tracer.matched(step, identities, names)
    if tracer.count(matched) != 1:
        raise Ambiguous(
            "Several input occurrences produce this window result and none was captured. "
            "Use separate pipeline nodes for these stages."
        )
    return step.base.where(
        *(
            b.rowid(alias).isin(query=b.select_from(matched.copy(), "matched", b.column(name)))
            for alias, name in names.items()
        )
    )


def current_conditions(tracer, step, names):
    """Pin each relation's row identity column to the explained occurrence."""
    if conditions := tracer.witnesses(names):
        return conditions
    current = current_rows(tracer, step)
    return [
        b.column(name).eq(b.project(current, [b.rowid(alias)]).subquery()) for alias, name in names.items()
    ]


def partition_rows(step, current, window):
    """Match computed, typed partition keys, including NULL, before running any window."""
    result = step.base.copy()
    for key in window.args.get("partition_by") or []:
        anchor = b.project(current, [key.copy()]).subquery(copy=False)
        result.where(b.same(key.copy(), anchor), copy=False)
    return result


def qualify_context(tracer, step):
    predicate = step.tree.args["qualify"].this
    current = current_rows(tracer, step)
    branches = []
    for window in predicate.find_all(exp.Window):
        if not isinstance(window.this, RANKING):
            raise Coverage("Selection by this QUALIFY window has no exact ranking provenance rule.")
        rows = partition_rows(step, current, window)
        branches.extend(tracer.contributions(window.find_all(exp.Column), rows).branches)
    scalar = [c for c in predicate.find_all(exp.Column) if not c.find_ancestor(exp.Window)]
    branches.extend(tracer.contributions(scalar, current).branches)
    return Cells(tuple(branches))


class WindowVisitor(Visitor):
    kind = "window"

    @staticmethod
    def accepts(step):
        return step.target.find(exp.Window) is not None

    def visit(self, step):
        windows = list(step.target.find_all(exp.Window))
        if len(windows) != 1:
            raise Coverage(
                "Expressions containing multiple independent windows require separate output columns."
            )
        window = windows[0]
        function = navigation(window) or window.this
        selection = None
        if isinstance(function, exp.Filter):
            function, selection = function.this, function.expression.this
        if any(isinstance(arg, exp.Order) for arg in function.iter_expressions()):
            raise Coverage("Argument-level window ordering needs a separately captured selection order.")
        if not isinstance(function, AGGREGATES + NAVIGATION + RANKING):
            # Name the DuckDB function, not the parser's node class.
            name = sql(function).split("(", 1)[0]
            raise Coverage(f"Window function {name} does not yet have an exact provenance rule.")
        if step.tree.args.get("distinct") and not step.tree.args.get("qualify"):
            if isinstance(function, NAVIGATION):
                raise Ambiguous("A DISTINCT navigation value has no captured neighboring occurrence.")
            partition = self.distinct_partitions(step, window)
        else:
            partition = partition_rows(step, current_rows(self.tracer, step), window)
        if (
            isinstance(function, (exp.RowNumber, exp.Ntile))
            and window not in step.expressions
            and self.has_peers(partition, window)
        ):
            raise Ambiguous(
                "The ordering of tied ranks inside this expression was not captured. Project the rank separately."
            )
        columns = list(function.find_all(exp.Column))
        if isinstance(function, RANKING):
            columns = list((window.args.get("order") or window).find_all(exp.Column))
        elif isinstance(function, exp.Count) and isinstance(function.this, exp.Star):
            columns = self.tracer.first_columns()
        context_columns = [*columns, *step.conditions, *window.find_all(exp.Column)]
        if isinstance(function, NAVIGATION):
            return self.neighbor(step, window, function, columns, partition)
        rows = partition if isinstance(function, RANKING) else self.frame(step, window, partition)
        context = self.tracer.contributions(context_columns, rows)
        if step.all_context:
            return Trace(context, context)
        if isinstance(function, RANKING):
            return Trace(self.tracer.contributions(columns, rows), context)
        if selection:
            rows = rows.where(selection.copy())
        argument = function.this
        distinct = None
        if isinstance(argument, exp.Distinct):
            if len(argument.expressions) != 1:
                raise Coverage("Multi-expression distinct windows are not yet supported.")
            argument = argument.expressions[0]
            if isinstance(function, exp.Count):
                distinct = distinct_values(rows, argument)
        if argument and not isinstance(argument, exp.Star):
            rows = rows.where(b.not_null(argument.copy()))
            if isinstance(function, (exp.Min, exp.Max)):
                chosen = b.project(rows, [type(function)(this=argument.copy())]).subquery(copy=False)
                rows.where(b.same(argument.copy(), chosen), copy=False)
            if step.distinct_key is not ...:
                rows.where(distinct_match(rows, argument, step.distinct_key), copy=False)
        return Trace(self.tracer.contributions(columns, rows), context, distinct)

    def distinct_partitions(self, step, window):
        keys = window.args.get("partition_by")
        if not keys:
            return step.base
        fields = [
            exp.PropertyEQ(this=b.identifier(f"k{i}"), expression=key.copy()) for i, key in enumerate(keys)
        ]
        partition = exp.Struct(expressions=fields)
        matched = self.tracer.matched(step, [partition.as_("_dp_partition")], {})
        selected = b.select_from(matched, "matched", b.column("_dp_partition"))
        return step.base.where(partition.isin(query=selected))

    def neighbor(self, step, window, function, columns, partition):
        if not simple_navigation(function):
            raise Coverage("Navigation with a row-dependent offset or default has no exact provenance rule.")
        # Only a projected navigation captures its neighbor; one inside an expression
        # (value - LAG(value)) is replayed, which needs an ordering without peers.
        index = str(step.expressions.index(window)) if window in step.expressions else None
        unique = None
        branches = []
        for column in self.tracer.referenced(columns):
            data = self.tracer.sources[column.table]
            witness = self.tracer.dataset.witnesses.get(column.table, {})
            hidden = witness.get("navigation", {}).get(index)
            if not hidden and unique is None:
                unique = index in witness.get("ordered_navigation", []) or not self.has_peers(
                    partition, window
                )
            if hidden:
                selected = self.tracer.lookup(self.tracer.dataset.relation, hidden, self.tracer.row)
                condition = b.rowid(column.table).eq(b.value(selected))
            elif unique:
                selected = self.ordered_neighbor(step, window, partition, column.table)
                condition = b.rowid(column.table).isin(query=selected)
            elif index is None:
                raise Ambiguous(
                    "Tied rows make this navigation ambiguous inside an expression. "
                    "Project the navigation as its own column or add a unique ordering key."
                )
            else:
                raise OutsideCellLineage(
                    "This navigation value has no captured neighboring row. Run the node again to distinguish tied occurrences."
                )
            rows = exp.select("*").from_(b.table(data.relation, column.table)).where(condition)
            branches.extend(self.tracer.contributions([column], rows).branches)
        contributions = Cells(tuple(branches))
        keys = [c for c in window.find_all(exp.Column) if not c.find_ancestor(type(function))]
        context = Cells((*branches, *self.tracer.contributions(keys + step.conditions, partition).branches))
        return Trace(context if step.all_context else contributions, context)

    def ordered_neighbor(self, step, window, partition, alias):
        """Replay the navigation on row IDs only when the captured ordering was unique."""
        neighbor = window.copy()
        nav = navigation(neighbor)
        identity = b.rowid(alias)
        if isinstance(neighbor.this, exp.IgnoreNulls):
            identity = exp.If(this=nav.this.copy().is_(exp.Null()), true=exp.Null(), false=identity)
        nav.set("this", identity)
        if nav.args.get("default"):
            nav.set("default", exp.Null())
        names = {source: f"_dp_current_{i}" for i, source in enumerate(self.tracer.sources)}
        candidates = b.project(
            partition,
            [neighbor.as_("neighbor"), *(b.rowid(source).as_(name) for source, name in names.items())],
        )
        return b.select_from(candidates, "candidates", b.column("neighbor")).where(
            *current_conditions(self.tracer, step, names)
        )

    def has_peers(self, partition, window):
        order = window.args.get("order")
        keys = [e.this.copy() for e in order.expressions] if order else []
        peers = b.project(partition, [exp.Count(this=exp.Star())])
        if keys:
            peers.group_by(*keys, copy=False)
        peers.having(exp.Count(this=exp.Star()) > 1, copy=False)
        return bool(self.tracer.count(peers.limit(1)))

    def frame(self, step, window, partition):
        if not window.args.get("order") and not window.args.get("spec"):
            return partition
        spec = window.args.get("spec")
        if (
            spec
            and str(spec.args.get("kind")).upper() == "ROWS"
            and not (spec.args.get("start") == spec.args.get("end") == "UNBOUNDED")
            and self.has_peers(partition, window)
        ):
            raise Ambiguous(
                "Tied rows in this ROWS frame have no captured frame order. Add a unique ordering key."
            )
        # Keep the identities together: in a many-to-many join an independent list
        # per input would also match pairs that never occurred in the selected frame.
        aliases = list(self.tracer.sources)
        identity = exp.Struct(
            expressions=[
                exp.PropertyEQ(this=b.identifier(f"r{i}"), expression=b.rowid(alias))
                for i, alias in enumerate(aliases)
            ]
        )
        frame = window.copy()
        frame.set("this", exp.ArrayAgg(this=identity.copy()))
        row_names = {alias: f"_dp_current_{i}" for i, alias in enumerate(aliases)}
        if step.tree.args.get("distinct"):
            matched = self.tracer.matched(step, [frame.as_("_dp_frame")], {})
            selected = b.select_from(matched, "matched", exp.Unnest(expressions=[b.column("_dp_frame")]))
            return partition.where(identity.isin(query=selected))
        rows = b.project(
            partition,
            [
                frame.as_("_dp_frame"),
                *(b.rowid(alias).as_(name) for alias, name in row_names.items()),
            ],
        )
        selected = b.select_from(rows, "frames", exp.Unnest(expressions=[b.column("_dp_frame")]))
        selected.where(*current_conditions(self.tracer, step, row_names), copy=False)
        return partition.where(identity.isin(query=selected, copy=False))
