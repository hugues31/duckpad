"""Select the input cells of an aggregate over a group, window frame or pivot bucket."""

from math import ceil, floor

from sqlglot import exp

from ..sql_groups import PAIRED
from ..sqlast import sql
from ..util import uid
from . import builders as b
from .coverage import Ambiguous, Coverage
from .step import Trace, distinct_match, distinct_values

# SQLGlot canonicalizes built-ins (including aliases) to these keys. Native
# DuckDB aggregate calls retain their names through the lineage parser.
FAMILIES = {
    **dict.fromkeys(("min", "max"), "extreme"),
    **dict.fromkeys(
        (
            "first",
            "last",
            "anyvalue",
            "argmin",
            "argmax",
            "arbitrary",
            "arg_min_null",
            "arg_max_null",
            "arg_min_nulls_last",
            "arg_max_nulls_last",
        ),
        "occurrence",
    ),
    **dict.fromkeys(("median", "percentilecont", "percentiledisc"), "quantile"),
    **dict.fromkeys(("arrayagg", "groupconcat"), "ordered_members"),
    **dict.fromkeys(PAIRED, "paired"),
    **dict.fromkeys(("reservoir_quantile", "lttb"), "sample"),
    "mode": "mode",
}


def aggregate_name(aggregate):
    return aggregate.name.lower() if isinstance(aggregate, exp.AnonymousAggFunc) else aggregate.key


def family(aggregate):
    return FAMILIES.get(aggregate_name(aggregate), "members")


class AggregateRule:
    def __init__(self, tracer):
        self.tracer = tracer

    def trace(
        self, aggregate, rows, context, *, stored=None, witness=None, distinct_key=..., frame_order=None
    ):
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
        name = aggregate_name(aggregate)
        rule = family(aggregate)
        selector = rule == "occurrence"
        top_n = args[-1] if (selector and len(args) == 3) or (rule == "extreme" and len(args) == 2) else None
        value_args = args[:1] if selector or top_n else args
        columns = [c for arg in value_args for c in arg.find_all(exp.Column)]
        if isinstance(aggregate, exp.Count) and (not args or isinstance(argument, exp.Star)):
            columns = self.tracer.first_columns()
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
        if rule == "sample":
            raise Ambiguous(f"{name.upper()} needs the selected input occurrences from execution.")
        if witness:
            alias = next(iter(self.tracer.sources))
            rows.where(b.rowid(alias).eq(self.tracer.recorded(witness)), copy=False)
            return Trace(self.tracer.contributions(columns, rows), context)
        if selector or top_n:
            if top_n and (distinct or not isinstance(top_n, exp.Literal) or not top_n.is_int):
                raise Coverage("Top-N lineage needs a fixed count and the original ranked occurrences.")
            if not order and isinstance(aggregate, (exp.First, exp.Last)):
                order = frame_order
            return self.selected(stored, aggregate, name, args, order, columns, rows, context, top_n)
        if argument is not None and not isinstance(argument, exp.Star):
            if not isinstance(aggregate, exp.ArrayAgg):
                required = args[:2] if rule == "paired" else args[:1]
                rows.where(*(b.not_null(arg.copy()) for arg in required), copy=False)
            if isinstance(aggregate, exp.CountIf):
                rows.where(argument.copy(), copy=False)
            if rule == "extreme":
                extreme = b.project(rows, [type(aggregate)(this=argument.copy())]).subquery()
                rows.where(b.same(argument.copy(), extreme), copy=False)
        if rule == "mode" and argument is not None:
            if stored is None:
                raise Coverage("Project MODE separately to identify the selected value when frequencies tie.")
            rows.where(b.same(argument.copy(), stored), copy=False)
        if rule == "quantile":
            rows = self.quantile(rows, aggregate, argument, args, within, distinct)
        groups = None
        if distinct and isinstance(aggregate, exp.Count) and argument is not None:
            groups = distinct_values(rows, argument)
            if distinct_key is not ...:
                rows.where(distinct_match(rows, argument, distinct_key), copy=False)
        contributions = self.tracer.contributions(columns, rows)
        ordering = order or frame_order
        if rule == "ordered_members" and ordering is not None and argument is not None:
            keys = [item.this for item in ordering.expressions]
            # If the aggregate value depends only on the ordering keys, permuting
            # peers cannot change the sequence of values. Retain every equal occurrence.
            refs = set(argument.find_all(exp.Column))
            if not refs.issubset(keys) and any(
                c.table in self.tracer.sources for key in keys for c in key.find_all(exp.Column)
            ):
                # A tied key with distinct values admits different sequences. The count
                # includes NULL as a value because LIST preserves null elements.
                value = exp.Struct(
                    expressions=[exp.PropertyEQ(this=b.identifier("v"), expression=argument.copy())]
                )
                peers = b.project(rows, [b.value(1)]).group_by(*(key.copy() for key in keys))
                peers.having(exp.Count(this=exp.Distinct(expressions=[value])) > 1, copy=False)
                if self.tracer.count(peers.limit(1)):
                    # Every member still contributes: only their sequence is unknown.
                    # Keep the exact cells in row order rather than claim the aggregate's.
                    return Trace(contributions, context, groups)
            contributions = contributions.ordered(ordering)
        return Trace(contributions, context, groups)

    def quantile(self, rows, aggregate, argument, args, within, distinct):
        """Keep all occurrences equal to the selected order statistics, including ties."""
        fraction = b.value(0.5) if isinstance(aggregate, exp.Median) else args[1]
        fractions = fraction.expressions if isinstance(fraction, exp.Array) else [fraction]
        descending = bool(within and within.expression.expressions[0].args.get("desc"))
        discrete = isinstance(aggregate, exp.PercentileDisc)
        if isinstance(aggregate, exp.Median):
            # DuckDB interpolates quantitative types but takes the lower middle of ordinal types.
            dtype = self.tracer.cursor.execute(
                "DESCRIBE " + sql(b.project(rows, [argument.copy()]))
            ).fetchone()[1]
            kind = exp.DataType.build(dtype, dialect="duckdb").this
            interpolated = (
                (exp.DataType.NUMERIC_TYPES - {exp.DType.BIT})
                | exp.DataType.TEMPORAL_TYPES
                | {exp.DType.INTERVAL}
            )
            discrete = kind not in interpolated
        eligible = b.project(rows, [argument.as_("v")])
        if distinct:
            eligible = eligible.distinct()
        size = None
        positions = []
        for q in fractions:
            negative = isinstance(q, exp.Neg)
            q = q.this if negative else q
            if not isinstance(q, exp.Literal) or q.is_string:
                raise Coverage("Quantile lineage needs a constant fraction.")
            descend = descending != negative
            if discrete:
                # DuckDB's discrete selection is its own result. A negative fraction counts from the top.
                positions.append(exp.Neg(this=q.copy()) if descend else q.copy())
                continue
            if size is None:
                size = self.tracer.count(eligible)
            if not size:
                return rows.where(exp.false())
            # DuckDB interpolates between 0-based positions floor and ceil of (n - 1) * q.
            # A discrete fraction centred on an ascending position selects exactly that value,
            # in linear time instead of a sort of every eligible row.
            rank = (size - 1) * float(q.this)
            for k in dict.fromkeys((floor(rank), ceil(rank))):
                k = size - 1 - k if descend else k
                positions.append(exp.Literal.number(repr((k + 0.5) / size)))
        if not positions:
            return rows.where(exp.false())
        chosen = exp.func("quantile_disc", b.column("v"), exp.Array(expressions=positions))
        selected = b.select_from(eligible, "eligible", exp.Unnest(expressions=[chosen]))
        return rows.where(argument.copy().isin(query=selected))

    def selected(self, stored, aggregate, name, args, order, columns, rows, context, top_n):
        """Rank eligible rows. A tie across the selection boundary needs occurrence evidence."""
        argument = args[0]
        ordering = [e.copy() for e in order.expressions] if order else []
        if family(aggregate) == "extreme" or len(args) >= 2:
            key = argument if family(aggregate) == "extreme" else args[1]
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
            if stored is not None:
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
