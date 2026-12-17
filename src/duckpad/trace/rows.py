"""Row-preserving steps: projections, filters, joins and DISTINCT.

Each output row comes from one row of every source relation. The explained row's
captured witnesses, or else its unique matching occurrence, identify those rows.
"""

from sqlglot import exp

from ..reshape import filtering_join
from ..volatile import draw_comparison
from . import builders as b
from .coverage import Ambiguous, Coverage, OutsideCellLineage
from .filtering_join import FilteringJoin
from .step import Cells, Trace, Visitor
from .window import current_rows


class RowVisitor(Visitor):
    def visit(self, step):
        tracer = self.tracer
        if step.tree.args.get("qualify"):
            rows = current_rows(tracer, step)
            return Trace(
                tracer.contributions(step.columns, rows), tracer.contributions(step.conditions, rows)
            )
        row_names = {alias: f"_dp_row_{i}" for i, alias in enumerate(tracer.sources)}
        data = tracer.dataset
        if data.volatile_values and not row_names:
            return Trace(Cells(), Cells())
        sampled = step.tree.find(exp.TableSample) is not None
        if (
            (
                sampled
                or step.selected is not None
                or (step.tree.args.get("distinct") and step.tree.args["distinct"].args.get("on"))
                or data.volatile_values
                or data.set_query
                or data.id.startswith("set_stage_")
            )
            and row_names
            and all(
                data.witnesses.get(alias, {}).get("dataset") == source.id
                for alias, source in tracer.sources.items()
            )
        ) or tracer.identified(step):
            # A captured join or projection identifies every input occurrence.
            # Read those identities directly, including NULL on an unmatched side,
            # instead of comparing every output value of the step.
            captured = []
            for alias, name in row_names.items():
                witness = data.witnesses[alias]["column"]
                captured.append(b.value(tracer.lookup(data.relation, witness, tracer.row)).as_(name))
            matched = exp.select(*captured)
        elif sampled:
            raise Coverage("This sample has no captured input occurrence for the selected row.")
        elif data.volatile_values:
            raise OutsideCellLineage("This volatile projection has no captured input row for every relation.")
        else:
            identities = [b.rowid(alias).as_(name, quoted=True) for alias, name in row_names.items()]
            matched = tracer.matched(step, identities, row_names)
            if not data.witnesses and not step.tree.args.get("distinct") and tracer.count(matched) > 1:
                raise Ambiguous(
                    "This composed SQL step has indistinguishable duplicate occurrences without captured row witnesses. Recompute the node to capture supported stages."
                )
        conditions = step.conditions
        if draw_comparison(step.target) and not step.columns:
            conditions = [*conditions, *tracer.first_columns()]
        context = tracer.from_matched(conditions, matched, row_names)
        return Trace(
            context if step.all_context else tracer.from_matched(step.columns, matched, row_names), context
        )


class DistinctVisitor(RowVisitor):
    kind = "distinct"

    @staticmethod
    def accepts(step):
        return bool(step.tree.args.get("distinct"))


class JoinVisitor(RowVisitor):
    kind = "join"

    def visit(self, step):
        if join := filtering_join(step.tree):
            tracer = self.tracer
            tracer.kind = join.kind.lower()
            return FilteringJoin(step.tree, join, tracer.dataset, tracer.sources).origin(tracer, step)
        return super().visit(step)

    @staticmethod
    def accepts(step):
        return bool(step.tree.args.get("joins"))


class FilterVisitor(RowVisitor):
    kind = "filter"

    @staticmethod
    def accepts(step):
        return bool(step.tree.args.get("where") or step.tree.args.get("qualify"))


class ProjectionVisitor(RowVisitor):
    kind = "projection"

    @staticmethod
    def accepts(step):
        return True
