"""Reconstruct selected LATERAL occurrences from an outer identity and CTAS order."""

from sqlglot import exp

from ..lateral_sql import lateral_read, resolve_order
from ..sqlast import sql
from ..util import qi
from . import builders as b
from .aggregate_rule import AggregateRule
from .coverage import Coverage
from .describe import Display
from .step import Cells, Trace


def result_key(values):
    """Compare results by spelling: collated text, -0.0 and intervals stay distinct."""
    return exp.Array(
        expressions=[exp.Anonymous(this="encode", expressions=[exp.cast(v, "VARCHAR")]) for v in values]
    )


class LateralProof:
    def __init__(self, tree, data, sources):
        self.read = read = lateral_read(tree)
        if not read:
            raise Coverage("The recorded LATERAL relation could not be resolved.")
        self.outer, self.inner = read.outer.alias_or_name, read.inner.alias_or_name
        witness = data.witnesses.get(self.outer, {})
        if witness.get("dataset") != sources[self.outer].id or not witness.get("nested"):
            raise Coverage("This LATERAL relation needs its original outer occurrence.")
        self.data, self.witness = data, witness["column"]
        resolve_order(read.select)

    def replay(self, outer_rows):
        """Replay the native page only for candidate outer occurrences."""
        read = lateral_read(self.read.tree.copy())
        read.break_ties()
        inner_id = read.expose_inner()
        read.tree.set("order", None)
        # A filter outside the lateral join can run after decorrelation. Restrict its
        # left input explicitly, exposing the same physical rowid in the derived table.
        outer_id = b.rowid(self.outer)
        pinned = exp.select("*", outer_id.copy()).from_(read.outer.copy()).where(outer_rows)
        read.outer.replace(pinned.subquery(self.outer))
        return read.tree, outer_id, inner_id

    def stored_key(self):
        return result_key(exp.column(self.data.stored(c["name"]), quoted=True) for c in self.data.columns)

    def member(self, tracer, row):
        # Stored rows keep DuckDB's order. Among the equal results of one outer
        # occurrence, the nth stored row stands for the nth inner occurrence.
        key = self.stored_key()
        recorded = f"(SELECT {sql(key)} FROM {qi(self.data.relation)} WHERE rowid={int(tracer.row)})"
        position = tracer.cursor.execute(
            f"SELECT count(*) FROM {qi(self.data.relation)} "
            f"WHERE {qi(self.witness)}=? AND rowid<? AND {sql(key)}={recorded}",
            [row, tracer.row],
        ).fetchone()[0]
        replay, _, member = self.replay(b.rowid(self.outer).eq(row))
        produced = result_key(e.unalias() for e in replay.expressions)
        query = (
            b.project(replay, [member])
            .where(produced.eq(exp.maybe_parse(recorded, dialect="duckdb")))
            .order_by(member.copy())
            .limit(1)
            .offset(position)
        )
        record = tracer.cursor.execute(sql(query)).fetchone()
        if record is None:
            raise Coverage("The selected LATERAL occurrence could not be replayed.")
        return record[0]

    def origin(self, tracer, index, all_context):
        read = self.read
        row = tracer.lookup(self.data.relation, self.witness, tracer.row)
        pinned = exp.select("*").from_(read.outer).where(b.rowid(self.outer).eq(row))
        rows = exp.select("*").from_(read.inner)
        padded = False
        if read.aggregate:

            def bind(c):
                if isinstance(c, exp.Column) and c.table == self.outer:
                    return b.project(pinned, [c.copy()]).subquery()
                return c

            rows.where(read.predicate.transform(bind), copy=False)
        else:
            member = self.member(tracer, row)
            padded = member is None
            rows.where(exp.false() if padded else b.rowid(self.inner).eq(member), copy=False)

        values = {e.alias_or_name: exp.Null() if padded else e.unalias() for e in read.select.expressions}
        target = (
            read.tree.expressions[index]
            .unalias()
            .transform(
                lambda c: (
                    values[c.name].copy()
                    if isinstance(c, exp.Column) and c.table == read.lateral.alias
                    else c
                )
            )
        )
        display = Display(tracer, read.tree)
        tracer.expression = display.nested(target)

        def cells(columns):
            cols = list(columns)
            left = tracer.contributions([c for c in cols if c.table == self.outer], pinned)
            right = tracer.contributions([c for c in cols if c.table == self.inner], rows)
            return Cells(left.branches + right.branches)

        conditions = list(read.predicate.find_all(exp.Column))
        if (order := read.select.args.get("order")) and not padded:
            conditions.extend(order.find_all(exp.Column))
        context = cells(conditions)
        clauses = [read.predicate, read.select.args.get("order"), read.select.args.get("limit")]
        tracer.calculation = {
            "selection": [display.nested(c) for c in clauses if c],
            "context_role": "selection",
        }
        if isinstance(target, exp.Count) and (target.this is None or isinstance(target.this, exp.Star)):
            contributions = cells(c for c in tracer.first_columns() if c.table == self.inner)
        elif isinstance(target, exp.AggFunc):
            contributions = AggregateRule(tracer).trace(target, rows, context).contributions
        else:
            contributions = cells(target.find_all(exp.Column))
        return Trace(context if all_context else contributions, context)

    def output_rows(self, inputs):
        read = self.read
        output, witness = qi(self.data.relation), qi(self.witness)
        parts = []
        if rows := inputs.get(self.outer):
            parts.append(f"SELECT rowid FROM {output} WHERE {witness} IN ({rows})")
        if rows := inputs.get(self.inner):
            candidates = (
                exp.select(b.rowid(self.outer))
                .from_(read.outer)
                .join(
                    exp.select("*")
                    .from_(read.inner)
                    .where(b.rowid(self.inner).isin(query=exp.maybe_parse(rows, dialect="duckdb")))
                    .subquery(self.inner),
                    on=read.predicate.copy(),
                    join_type="semi",
                )
            )
            if read.aggregate:
                parts.append(f"SELECT rowid FROM {output} WHERE {witness} IN ({sql(candidates)})")
            else:
                # Match ordinals only inside outer occurrences that could contain a
                # requested inner row. Filtering the page itself before ranking would
                # promote rows that lost the original LIMIT.
                candidates_name = "_dp_lateral_candidates"
                ids = exp.select("id").from_(candidates_name)
                replay, outer_id, member = self.replay(b.rowid(self.outer).isin(query=ids))
                produced = result_key(e.unalias() for e in replay.expressions)
                rank = exp.Window(
                    this=exp.RowNumber(),
                    partition_by=[outer_id.copy(), produced.copy()],
                    order=exp.Order(expressions=[exp.Ordered(this=member.copy())]),
                )
                replay = b.project(
                    replay, [outer_id.as_("id"), produced.as_("k"), member.as_("member"), rank.as_("pos")]
                )
                key = sql(self.stored_key())
                parts.append(
                    f"(WITH {candidates_name}(id) AS MATERIALIZED ({sql(candidates)}), "
                    f"matches AS ({sql(replay)}), retained AS ("
                    f"SELECT rowid, {witness} AS id, {key} AS k, row_number() OVER "
                    f"(PARTITION BY {witness}, {key} ORDER BY rowid) AS pos FROM {output} "
                    f"WHERE {witness} IN (SELECT id FROM {candidates_name})) "
                    f"SELECT retained.rowid FROM retained JOIN matches USING (id,k,pos) "
                    f"WHERE matches.member IN ({rows}))"
                )
        return " UNION ".join(parts) or "SELECT NULL::BIGINT AS rowid WHERE FALSE"

    def rejection(self, matcher):
        return {
            "kind": "rejection",
            "condition": "LATERAL row selection",
            "result": False,
            "evaluated": "The input occurrence belongs to no retained LATERAL row.",
            "cells": [],
        }
