"""Reconstruct nested comparison and value cells for one retained outer occurrence."""

from sqlglot import exp

from ..nested_sql import nested_read
from ..sqlast import explained, sql
from ..util import uid
from . import builders as b
from .aggregate_rule import AggregateRule
from .coverage import Coverage
from .describe import Display
from .rejection import cell_refs
from .step import Cells, Trace


class NestedProof:
    def __init__(self, tree, data, sources):
        self.read = read = nested_read(tree)
        if not read:
            raise Coverage("The recorded nested query could not be resolved.")
        self.outer, self.inner = read.outer.alias_or_name, read.inner.alias_or_name
        witness = data.witnesses.get(self.outer, {})
        if witness.get("dataset") != sources[self.outer].id or not witness.get("nested"):
            raise Coverage("The nested query needs the original outer row identity.")
        self.witness = witness["column"]
        self.data = data

    def display(self, owner, expression):
        """Readable SQL: input node names instead of storage relations and generation IDs."""
        relations = {data.relation: data for data in owner.sources.values()}

        def public(node):
            if isinstance(node, exp.Table) and (data := relations.get(node.name)):
                node.set("this", exp.to_identifier(data.node))
            elif (
                isinstance(node, exp.Column)
                and (data := owner.sources.get(node.table))
                and node.table == data.table
            ):
                node.set("table", exp.to_identifier(data.node))
            return node

        return explained(Display(owner, self.read.tree)(expression).transform(public, copy=False))

    def comparison(self):
        read = self.read
        if read.kind == "all":
            return exp.GT(this=read.left.copy(), expression=read.value.copy())
        return read.left.copy().eq(read.value.copy())

    def evidence(self, mark):
        """Predicate over the two input roles for the explained SQL truth value."""
        read = self.read
        if read.kind in {"array", "scalar"}:
            return read.predicate.copy()
        negative = read.kind in {"not_exists", "not_in"}
        if read.kind in {"exists", "not_exists"}:
            # When no row matches, the terms local to either side restrict the comparison
            # domain: a false outer-only term leaves no inner row that could change it.
            if mark != negative:
                return read.predicate.copy()
            terms = read.predicate.flatten() if isinstance(read.predicate, exp.And) else [read.predicate]
            return b.every(t.copy() for t in terms if len({c.table for c in t.find_all(exp.Column)}) <= 1)
        compare = self.comparison()
        if mark is None:
            compare = exp.Is(this=compare, expression=exp.Null())
        elif read.kind != "all" and mark == negative:
            compare = exp.true()
        elif read.kind == "all" and not mark:
            compare = exp.not_(compare)
        return exp.and_(read.predicate.copy(), compare)

    def group_filter(self):
        """Inner rows of the groups that passed HAVING, or None without GROUP BY."""
        read = self.read
        if read.select.args.get("group"):
            # Distinct native groups can compare equal after the outer operand's
            # implicit cast or collation. Only groups which passed HAVING count.
            return read.value.copy().isin(query=read.select.copy())
        return None

    def comparison_rows(self):
        rows = exp.select("*").from_(self.read.inner)
        if (group := self.group_filter()) is not None:
            rows.where(group, copy=False)
        return rows

    def fields(self):
        read = self.read
        fields = list(read.predicate.find_all(exp.Column))
        if read.left is not None:
            fields.extend(self.comparison().find_all(exp.Column))
        if group := read.select.args.get("group"):
            fields.extend(group.find_all(exp.Column))
            fields.extend(
                read.select.args["having"].find_all(exp.Column) if read.select.args.get("having") else ()
            )
        return fields

    def origin(self, tracer, index, all_context):
        read = self.read
        field = read.tree.expressions[index].unalias()
        tracer.expression = self.display(tracer, field)
        row = tracer.lookup(self.data.relation, self.witness, tracer.row)
        pinned = exp.select("*").from_(read.outer).where(b.rowid(self.outer).eq(row))
        active = read.index in (None, index)
        nested_value = active and read.index == index
        outer_fields = [] if nested_value else list(field.find_all(exp.Column))
        values = tracer.contributions(outer_fields, pinned)
        conditions = self.fields() if active else []
        if (where := read.tree.args.get("where")) and where.this is not read.expression:
            conditions.extend(where.find_all(exp.Column))
        left = tracer.contributions([c for c in conditions if c.table == self.outer], pinned)
        context = left
        if active:
            mark = True
            if nested_value and read.kind not in {"scalar", "array"}:
                mark = tracer.lookup(
                    self.data.relation, self.data.stored(self.data.columns[index]["name"]), tracer.row
                )
            predicate = self.evidence(mark)

            # Keep key values in DuckDB so collation, decimal scale and timestamp
            # precision survive binding. Only the pinned outer row enters the probe.
            def bind(node):
                if isinstance(node, exp.Column) and node.table == self.outer:
                    return b.project(pinned, [node.copy()]).subquery()
                return node

            rows = self.comparison_rows().where(predicate.transform(bind))
            right = tracer.contributions([c for c in conditions if c.table == self.inner], rows)
            context = Cells(left.branches + right.branches)
            if nested_value and read.kind in {"array", "scalar"}:
                value = read.value
                if read.kind == "array":
                    if order := read.select.args.get("order"):
                        projected = read.select.expressions[0].alias_or_name

                        def order_key(node):
                            if isinstance(node, exp.Column) and not node.table and node.name == projected:
                                return value.copy()
                            return node

                        order = order.transform(order_key)
                        order.set("this", value.copy())
                    value = exp.ArrayAgg(this=order or value.copy())
                if isinstance(value, exp.AggFunc):
                    values = AggregateRule(tracer).trace(value, rows, context).contributions
                else:
                    values = tracer.contributions(value.find_all(exp.Column), rows)
            tracer.calculation = {
                "selection": [self.display(tracer, read.expression)],
                "context_role": "selection",
            }
            if read.kind not in {"array", "scalar"}:
                tracer.calculation["selection_evaluated"] = ["NULL" if mark is None else str(mark).upper()]
        return Trace(context if all_context else values, context)

    def output_rows(self, inputs):
        read = self.read
        output = b.table(self.data.relation, uid("nested_result_"))
        identity = b.column(self.witness, output.alias_or_name)
        parts = []
        if rows := inputs.get(self.outer):
            selected = exp.maybe_parse(rows, dialect="duckdb")
            parts.append(
                exp.select(b.rowid(output.alias_or_name)).from_(output).where(identity.isin(query=selected))
            )
        rows = inputs.get(self.inner)
        anti_filter = read.index is None and read.kind in {"not_in", "not_exists"}
        if rows and not anti_filter:
            selected = exp.maybe_parse(rows, dialect="duckdb")
            # Push the traced right occurrences below the join. Keep each MARK
            # branch separate so TRUE equality can use the native hash semi join.
            pinned = (
                self.comparison_rows().where(b.rowid(self.inner).isin(query=selected)).subquery(self.inner)
            )
            marked = read.index is not None and read.kind not in {"scalar", "array"}
            for mark in (True, False, None) if marked else (True,):
                if mark is None and read.kind in {"exists", "not_exists"}:
                    continue
                candidates = (
                    exp.select(b.rowid(self.outer))
                    .from_(read.outer)
                    .join(pinned, on=self.evidence(mark), join_type="semi")
                )
                part = (
                    exp.select(b.rowid(output.alias_or_name))
                    .from_(output)
                    .where(identity.isin(query=candidates))
                )
                if marked:
                    stored = b.column(
                        self.data.stored(self.data.columns[read.index]["name"]), output.alias_or_name
                    )
                    part.where(b.same(stored, b.value(mark)), copy=False)
                parts.append(part)
        if not parts:
            return "SELECT NULL::BIGINT AS rowid WHERE FALSE"
        return (" UNION " if inputs.get(self.outer) and rows else " UNION ALL ").join(
            sql(part) for part in parts
        )

    def rejection(self, matcher):
        read = self.read
        condition = self.display(matcher, read.expression)
        evidence = []
        detail = "The input occurrence reaches no retained output."
        if self.outer in matcher.aliases:
            pinned = exp.select("*").from_(read.outer).where(b.rowid(self.outer).eq(matcher.row))
            if read.index is not None:
                # A projected nested value keeps every row: only the outer WHERE discards.
                where = read.tree.args.get("where")
                verdict = where and matcher.predicate(where.this, pinned, "where", evidence=True)
                if not verdict:
                    raise Coverage("No captured output row matches; this SQL selection is not yet covered.")
                return verdict
            mark = matcher.cursor.execute(sql(b.project(pinned, [read.expression.copy()]))).fetchone()[0]
            detail = "The nested predicate evaluated to " + (
                "NULL." if mark is None else str(mark).upper() + "."
            )
            pairs = pinned.join(read.inner, on=self.evidence(mark))
            if (group := self.group_filter()) is not None:
                pairs.where(group, copy=False)
            record = matcher.cursor.execute(sql(b.project(pairs, [b.rowid(self.inner)]).limit(1))).fetchone()
            evidence = cell_refs(
                matcher,
                list(dict.fromkeys(self.fields())),
                {self.outer: matcher.row, self.inner: record[0] if record else None},
            )
        return {
            "kind": "rejection",
            "condition": condition,
            "result": False,
            "evaluated": detail,
            "cells": evidence,
        }
