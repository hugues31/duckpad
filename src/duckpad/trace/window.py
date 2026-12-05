"""Explain windows over the selected occurrence's partition of the joined inputs."""

from sqlglot import exp

from ..sql_windows import NAVIGATION, RANKING, navigation, position_window, rows_frame, simple_navigation
from ..sqlast import sql
from ..util import uid
from . import builders as b
from .aggregate_rule import AggregateRule
from .coverage import Ambiguous, Coverage, OutsideCellLineage
from .step import Cells, Trace, Visitor


def is_fill(function):
    return isinstance(function, exp.Anonymous) and function.name.lower() == "fill"


# The most row IDs of a bounded ROWS frame inlined as literals.
MEMBER_LITERALS = 1024


def row_offsets(spec):
    """Literal ROWS bounds as offsets from the current row, None for an unbounded side, and the exclusion."""
    offsets = []
    for side in ("start", "end"):
        bound = spec.args.get(side) or "CURRENT ROW"
        if bound == "CURRENT ROW":
            offsets.append(0)
        elif bound == "UNBOUNDED":
            offsets.append(None)
        elif isinstance(bound, exp.Literal) and bound.is_int:
            sign = -1 if str(spec.args.get(side + "_side")).upper() == "PRECEDING" else 1
            offsets.append(sign * int(bound.this))
        else:
            return None
    exclude = spec.args.get("exclude")
    # With a unique order, the current row is its own peer group and has no ties.
    offsets.append(bool(exclude) and exclude.name in ("CURRENT ROW", "GROUP"))
    return offsets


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
        rows = partition_rows(step, current, window)
        visitor = WindowVisitor(tracer)
        if nav := navigation(window):
            branches.extend(visitor.neighbor(step, window, nav, rows).context.branches)
        elif is_fill(window.this):
            branches.extend(visitor.fill(step, window, window.this, rows).context.branches)
        else:
            columns = list(window.find_all(exp.Column))
            if not isinstance(window.this, RANKING):
                rows, _ = visitor.frame(step, window, rows)
                if window.find(exp.Count) and window.find(exp.Star):
                    columns.extend(tracer.first_columns())
            branches.extend(tracer.contributions(columns, rows).branches)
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
        if isinstance(function, exp.Filter):
            function = function.this
        if not isinstance(function, (exp.AggFunc, *NAVIGATION, *RANKING)) and not is_fill(function):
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
        if is_fill(function):
            return self.fill(step, window, function, partition)
        if isinstance(function, NAVIGATION):
            return self.neighbor(step, window, function, partition)
        if isinstance(function, RANKING):
            if any(isinstance(arg, exp.Order) for arg in function.iter_expressions()):
                raise Coverage("Argument ordering on a ranking function needs its frame-relative rank.")
            rows, frame_order = partition, None
        else:
            rows, frame_order = self.frame(step, window, partition)
        context = self.tracer.contributions(context_columns, rows)
        if step.all_context:
            return Trace(context, context)
        if isinstance(function, RANKING):
            return Trace(self.tracer.contributions(columns, rows), context)
        stored = None
        if window in step.expressions:
            name = self.tracer.dataset.columns[step.expressions.index(window)]["name"]
            stored = self.tracer.recorded(self.tracer.dataset.stored(name))
        return AggregateRule(self.tracer).trace(
            function,
            rows,
            context,
            stored=stored,
            distinct_key=step.distinct_key,
            frame_order=frame_order,
        )

    def fill(self, step, window, function, partition):
        argument = function.expressions[0]
        order = argument if isinstance(argument, exp.Order) else window.args.get("order")
        argument = argument.this if isinstance(argument, exp.Order) else argument
        if not order or len(order.expressions) != 1:
            raise Coverage("FILL needs a single interpolation axis.")
        key = order.expressions[0].this
        current = current_rows(self.tracer, step)
        context = self.tracer.contributions([*window.find_all(exp.Column), *step.conditions], partition)
        if step.all_context:
            return Trace(context, context)
        if self.tracer.count(b.project(current.where(b.not_null(argument.copy())), [b.value(1)])):
            return Trace(self.tracer.contributions(argument.find_all(exp.Column), current), context)
        anchor = b.project(current, [key.copy()]).subquery()
        eligible = partition.where(b.not_null(argument.copy()), b.not_null(key.copy()))
        # Interpolation uses the nearest point on each side. At an end FILL
        # extrapolates from the two closest points on the available side.
        left = eligible.where(key.copy() <= anchor.copy()).order_by(key.copy().desc())
        right = eligible.where(key.copy() >= anchor.copy()).order_by(key.copy().asc())
        before = self.tracer.count(b.project(left, [key.copy()]).limit(1))
        after = self.tracer.count(b.project(right, [key.copy()]).limit(1))
        choices = b.union_all(
            [
                b.project(left, [key.copy()]).limit(1 if after else 2).subquery(),
                b.project(right, [key.copy()]).limit(1 if before else 2).subquery(),
            ]
        )
        chosen = eligible.where(key.copy().isin(query=choices))
        peers = b.project(chosen, [key.copy()]).group_by(key.copy()).having(exp.Count(this=exp.Star()) > 1)
        if self.tracer.count(peers.limit(1)):
            raise Ambiguous("Several observations share an interpolation coordinate.")
        return Trace(self.tracer.contributions(argument.find_all(exp.Column), chosen), context)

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

    def neighbor(self, step, window, function, partition):
        if not simple_navigation(function):
            raise Coverage("This navigation needs a captured argument ordering or subquery.")
        index = (
            str(step.expressions.index(window))
            if window in step.expressions
            else window.sql(dialect="duckdb")
        )
        unique = None
        branches = []
        argument = list(function.this.find_all(exp.Column))
        default = function.args.get("default")
        default_columns = list(default.find_all(exp.Column)) if default else []
        aliases = list(self.tracer.sources) if default_columns else {c.table for c in argument}
        neighbors = {}
        for alias in aliases:
            witness = self.tracer.dataset.witnesses.get(alias, {})
            hidden = witness.get("navigation", {}).get(index)
            if hidden:
                neighbor = self.tracer.lookup(self.tracer.dataset.relation, hidden, self.tracer.row)
            else:
                if unique is None:
                    unique = index in witness.get("ordered_navigation", []) or not self.has_peers(
                        partition, window
                    )
                if not unique:
                    if window not in step.expressions or index in witness.get("ambiguous_navigation", []):
                        raise Ambiguous(
                            "Tied rows make this navigation ambiguous without its captured neighbor."
                        )
                    raise OutsideCellLineage(
                        "This navigation value has no captured neighboring row. Run the node again to distinguish tied occurrences."
                    )
                selected = self.ordered_neighbor(step, window, partition, alias)
                record = self.tracer.cursor.execute(sql(selected)).fetchone()
                neighbor = record[0] if record else None
            neighbors[alias] = neighbor
            data = self.tracer.sources[alias]
            rows = (
                exp.select("*")
                .from_(b.table(data.relation, alias))
                .where(b.rowid(alias).eq(b.value(neighbor)))
            )
            branches.extend(
                self.tracer.contributions([c for c in argument if c.table == alias], rows).branches
            )
        current = current_rows(self.tracer, step)
        offset = function.args.get("offset")
        if default_columns and all(v is None for v in neighbors.values()):
            fallback = current.where(b.not_null(offset.copy())) if offset else current
            branches.extend(self.tracer.contributions(default_columns, fallback).branches)
        contributions = Cells(tuple(branches))
        keys = [c for c in window.find_all(exp.Column) if not c.find_ancestor(type(function))]
        context = Cells(
            (
                *branches,
                *self.tracer.contributions(keys + step.conditions, partition).branches,
                *self.tracer.contributions(offset.find_all(exp.Column) if offset else [], current).branches,
            )
        )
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

    def frame_order(self, window):
        key = position_window(window).sql(dialect="duckdb")
        return next(
            (
                w["frame_orders"].get(key)
                for w in self.tracer.dataset.witnesses.values()
                if "frame_orders" in w
            ),
            None,
        )

    def frame(self, step, window, partition):
        order = window.args.get("order")
        if not order and not window.args.get("spec"):
            return partition, order
        spec = window.args.get("spec")
        if (
            spec
            and spec.args.get("start") == spec.args.get("end") == "UNBOUNDED"
            and not spec.args.get("exclude")
        ):
            return partition, order
        if rows_frame(window):
            marker = self.frame_order(window)
            if marker and marker != "unique":
                return self.captured_frame(step, partition, window, marker)
            if marker != "unique" and self.has_peers(partition, window):
                raise Ambiguous(
                    "Tied rows in this ROWS frame have no captured frame order. Add a unique ordering key."
                )
        distinct = step.tree.args.get("distinct")
        order = window.args.get("order")
        if not spec and not distinct and order and len(order.expressions) == 1:
            # The default RANGE frame ends at the entire current peer group.
            item = order.expressions[0]
            key = item.this
            anchor = b.project(current_rows(self.tracer, step), [key.copy()]).subquery()
            prefix = key.copy() >= anchor.copy() if item.args.get("desc") else key.copy() <= anchor.copy()
            null_edge = key.copy() if item.args.get("nulls_first") else anchor.copy()
            return partition.where(exp.or_(prefix, null_edge.is_(exp.Null()))), order
        offsets = row_offsets(spec) if rows_frame(window) and not distinct else None
        if offsets and order and len(order.expressions) == 1:
            return self.nearest_rows(step, partition, order.expressions[0], *offsets), order
        if (
            rows_frame(window)
            and not distinct
            and not any(
                isinstance(spec.args.get(side), exp.Expression) and spec.args[side].find(exp.Column)
                for side in ("start", "end")
            )
        ):
            # A row belongs to the current frame exactly when its reversed frame contains
            # the current occurrence. A boolean window avoids building a list per input row.
            frame = window.copy()
            reverse = spec.copy()
            for side, other in (("start", "end"), ("end", "start")):
                bound = spec.args.get(other) or "CURRENT ROW"
                reverse.set(side, bound.copy() if isinstance(bound, exp.Expression) else bound)
                direction = str(spec.args.get(other + "_side") or "").upper()
                reverse.set(
                    side + "_side", {"PRECEDING": "FOLLOWING", "FOLLOWING": "PRECEDING"}.get(direction)
                )
            frame.set("spec", reverse)
            current = current_rows(self.tracer, step)
            identities = [b.rowid(a) for a in self.tracer.sources]
            # Use named fields so NULL outer-join identities retain their tuple positions.
            identity = exp.Struct(
                expressions=[
                    exp.PropertyEQ(this=b.identifier(f"r{i}"), expression=v) for i, v in enumerate(identities)
                ]
            )
            anchor = b.project(current, [identity.copy()]).subquery()
            frame.set("this", exp.LogicalOr(this=b.same(identity.copy(), anchor)))
            rows = b.project(partition, [identity.as_("rid"), frame.as_("included")])
            members = b.select_from(rows, "frames", b.column("rid")).where(b.column("included"))
            return partition.where(identity.isin(query=members)), order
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
            return partition.where(identity.isin(query=selected)), order
        rows = b.project(
            partition,
            [
                frame.as_("_dp_frame"),
                *(b.rowid(alias).as_(name) for alias, name in row_names.items()),
            ],
        )
        selected = b.select_from(rows, "frames", exp.Unnest(expressions=[b.column("_dp_frame")]))
        selected.where(*current_conditions(self.tracer, step, row_names), copy=False)
        return partition.where(identity.isin(query=selected, copy=False)), order

    def nearest_rows(self, step, partition, item, low, high, exclude):
        """A literal ROWS frame over a unique order holds the nearest rows on each side of the current one.

        Each side is a top-N over the partition. Replaying the window would sort every row.
        """
        key, desc, nulls_first = item.this, bool(item.args.get("desc")), bool(item.args.get("nulls_first"))
        current = current_rows(self.tracer, step)
        anchor = b.project(current, [key.copy()]).subquery()
        null_key = exp.and_(key.copy().is_(exp.Null()), b.not_null(anchor.copy()))
        null_anchor = exp.and_(anchor.copy().is_(exp.Null()), b.not_null(key.copy()))
        lower = key.copy() > anchor.copy() if desc else key.copy() < anchor.copy()
        higher = key.copy() < anchor.copy() if desc else key.copy() > anchor.copy()
        aliases = list(self.tracer.sources)
        # A plain row ID keeps the membership a cheap integer probe. Joined sources
        # use named fields so NULL outer-join identities retain their positions.
        identity = (
            b.rowid(aliases[0])
            if len(aliases) == 1
            else exp.Struct(
                expressions=[
                    exp.PropertyEQ(this=b.identifier(f"r{i}"), expression=b.rowid(a))
                    for i, a in enumerate(aliases)
                ]
            )
        )
        sides = (
            # Preceding rows, nearest first: distances max(1, -high) to -low.
            (
                exp.or_(lower, null_key if nulls_first else null_anchor),
                not desc,
                not nulls_first,
                high,
                low,
                -1,
            ),
            # Following rows, nearest first: distances max(1, low) to high.
            (exp.or_(higher, null_anchor if nulls_first else null_key), desc, nulls_first, low, high, 1),
        )
        members, ranges = [], []
        for condition, descending, first_nulls, near, far, sign in sides:
            first = max(1, sign * near) if near is not None else 1
            last = sign * far if far is not None else None
            if last is not None and last < first:
                continue
            if first == 1 and last is None:
                # Every row on this side: a predicate, without ordering or a semi-join.
                ranges.append(condition)
                continue
            rows = b.project(partition.where(condition), [identity.copy().as_("_dp_member")])
            rows = rows.order_by(exp.Ordered(this=key.copy(), desc=descending, nulls_first=first_nulls))
            if last is not None:
                rows = rows.limit(last - first + 1)
            if first > 1:
                rows = rows.offset(first - 1)
            members.append(rows.subquery())
        if (low is None or low <= 0) and (high is None or high >= 0) and not exclude:
            members.append(b.project(current, [identity.copy().as_("_dp_member")]).subquery())
        conditions = list(ranges)
        if members:
            union = b.union_all(members)
            found = None
            if len(aliases) == 1:
                # A bounded frame has few rows. Literal row IDs let DuckDB filter the scan,
                # where an IN subquery can plan a hash join over the whole partition.
                limited = b.select_from(union, "members", b.column("_dp_member")).limit(MEMBER_LITERALS + 1)
                found = [r for (r,) in self.tracer.cursor.execute(sql(limited)).fetchall()]
            if found is not None and len(found) <= MEMBER_LITERALS:
                if found:
                    conditions.append(identity.isin(*(b.value(r) for r in found)))
            else:
                conditions.append(identity.isin(query=union))
        if not conditions:
            return partition.where(exp.false())
        return partition.where(exp.or_(*conditions))

    def captured_frame(self, step, partition, window, column):
        spec = window.args["spec"]
        # The output stores input identities and a native partition-relative position.
        # Pin the identities together in joins so pairs from other partitions cannot match.
        alias = uid("_dp_positions_")
        position = exp.cast(b.column(column, alias), "BIGINT")
        current = int(self.tracer.lookup(self.tracer.dataset.relation, column, self.tracer.row))
        conditions = []
        for side in ("start", "end"):
            bound = spec.args.get(side)
            if bound == "UNBOUNDED":
                continue
            offset = b.value(current)
            if isinstance(bound, exp.Expression):
                if bound.find(exp.Column):
                    bound = b.project(current_rows(self.tracer, step), [bound.copy()]).subquery()
                offset = (
                    offset - bound.copy()
                    if str(spec.args.get(side + "_side")).upper() == "PRECEDING"
                    else offset + bound.copy()
                )
            conditions.append(position.copy() >= offset if side == "start" else position.copy() <= offset)
        exclude = spec.args.get("exclude")
        if exclude and exclude.name == "CURRENT ROW":
            conditions.append(position.copy().neq(b.value(current)))
        elif exclude and exclude.name in ("GROUP", "TIES"):
            anchor = current_rows(self.tracer, step)
            order = window.args.get("order")
            peers = b.every(
                b.same(item.this.copy(), b.project(anchor, [item.this.copy()]).subquery())
                for item in (order.expressions if order else [])
            )
            keep = peers.not_()
            if exclude.name == "TIES":
                keep = exp.or_(keep, position.copy().eq(b.value(current)))
            conditions.append(keep)
        records = b.table(self.tracer.dataset.relation, alias)
        identities = [
            b.same(b.rowid(source), b.column(self.tracer.dataset.witnesses[source]["column"], alias))
            for source in self.tracer.sources
        ]
        positions = partition.join(records, on=b.every(identities))
        rows = positions.where(*conditions)
        if any(step.tree.args.get(k) for k in ("qualify", "offset", "limit")):
            # Even a filtered output can retain every position in the requested frame.
            size = self.tracer.count(b.project(partition, [b.value(1)]))
            if exclude and exclude.name in ("GROUP", "TIES"):
                complete = self.tracer.count(b.project(positions, [b.value(1)])) == size
            else:
                slots = exp.select("1").from_(exp.func("range", b.value(1), b.value(size + 1)))
                bounds = [
                    condition.transform(lambda node: b.column("range") if node == position else node)
                    for condition in conditions
                ]
                complete = self.tracer.count(slots.where(*bounds)) == self.tracer.count(
                    b.project(rows, [b.value(1)])
                )
            if not complete:
                raise OutsideCellLineage(
                    "The post-window filter discarded positions inside this frame. Use a separate node for the filter."
                )
        return rows, exp.Order(expressions=[exp.Ordered(this=b.column(column, alias))])
