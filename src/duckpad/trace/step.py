"""One normalized SELECT step, analyzed for the explained output column."""

from dataclasses import dataclass
from typing import Any, NamedTuple

from sqlglot import exp

from ..conditional import CONDITIONALS
from ..reshape import filtering_join
from ..sql_groups import grouping_keys, mask_bit
from ..sqlast import has_filtering_join, has_grouping_sets, is_volatile, sql
from . import builders as b
from .conditional import Unwitnessed, selected_expression
from .coverage import Coverage, OutsideCellLineage


class Branch(NamedTuple):
    """Contribution records of one column of one relation."""

    query: exp.Select
    dataset: str
    column: str
    # Whether each stored row yields at most one record.
    once: bool


@dataclass(frozen=True)
class Cells:
    """Contribution records of an explained cell, as one query per column of a relation."""

    branches: tuple[Branch, ...] = ()
    order: exp.Order | None = None

    def ordered(self, order):
        return Cells(self.branches, order)

    def __bool__(self):
        return bool(self.branches)

    def __str__(self):
        """Every record as SQL, empty when there is none."""
        return sql(b.union_all(branch.query.copy() for branch in self.branches)) if self.branches else ""

    @property
    def exact(self):
        """Whether no cell can be yielded twice, so that its records need no deduplication.

        A branch repeats a row when its step joins relations. Two branches repeat a cell
        when they read the same column of one relation, as both sides of a self-join do.
        """
        cells = {(branch.dataset, branch.column) for branch in self.branches}
        return len(cells) == len(self.branches) and all(branch.once for branch in self.branches)


class Trace(NamedTuple):
    """Provenance of one output column: its contributions, the cells selecting them,
    and the clauses lineage groups distinct values by, as (FROM clause, value expression)."""

    contributions: Cells
    context: Cells
    distinct: tuple[str, str] | None = None

    @classmethod
    def combine(cls, parts):
        return cls(
            Cells(tuple(branch for part in parts for branch in part.contributions.branches)),
            Cells(tuple(branch for part in parts for branch in part.context.branches)),
        )


def distinct_values(rows, argument):
    """The Trace.distinct clauses: argument values over the rows a query selects."""
    values = b.project(rows, [argument.as_("_dp_distinct_value", quoted=True)])
    return sql(exp.From(this=values.subquery("_dp_distinct", copy=False))), "_dp_distinct_value"


def distinct_match(rows, argument, key):
    """Match the native value represented by the opaque JSON key from the group page."""
    value = b.column("_dp_value")
    candidates = b.project(rows, [argument.as_("_dp_value", quoted=True)])
    representative = b.select_from(candidates, "_dp_distinct", value.copy())
    encoded = exp.cast(exp.Anonymous(this="to_json", expressions=[value.copy()]), "VARCHAR")
    representative.where(encoded.eq(exp.Literal.string(key)), copy=False).limit(1, copy=False)
    return b.same(argument.copy(), representative.subquery(copy=False))


def unalias(expression):
    return expression.this if isinstance(expression, exp.Alias) else expression


def check_supported(tree, witnesses=None):
    if not isinstance(tree, exp.Select):
        raise Coverage("Lineage currently expects SELECT or a set operation at this step.")
    if tree.find(exp.Lateral):
        raise Coverage("This LATERAL subquery needs a mapping from each outer row to its inner occurrences.")
    if tree.args.get("distinct") and tree.args["distinct"].args.get("on") and not witnesses:
        if tree.args.get("joins") or tree.find(exp.AggFunc, exp.Group, exp.Window, exp.Subquery):
            raise Coverage("DISTINCT ON in this SQL step needs a captured winner.")
        raise OutsideCellLineage(
            "This DISTINCT ON generation has no winning input occurrence. Run the node again."
        )
    if has_filtering_join(tree) and not filtering_join(tree):
        raise Coverage(
            "This SEMI/ANTI join has no exact occurrence mapping. Use a single filtering join with a deterministic comparison in its own projection step."
        )
    if tree.args.get("group") and has_grouping_sets(tree.args["group"]) and tree.find(exp.Window):
        raise Coverage("A window over grouping sets needs a separately materialized grouped input.")


def cell_columns(tracer, tree, target):
    """Columns the target computes from, and columns of the conditions selecting its rows."""
    columns = list(target.find_all(exp.Column))
    if not columns and target.find(exp.AggFunc, exp.Window):
        columns = tracer.first_columns()
    conditions = [
        column
        for node in (tree.args.get("where"), *tree.args.get("joins", []))
        if node
        for column in node.find_all(exp.Column)
    ]
    for filtered in target.find_all(exp.Filter):
        selection = list(filtered.expression.find_all(exp.Column))
        columns = [c for c in columns if not any(c is selected for selected in selection)]
        conditions.extend(selection)
    return columns, conditions


@dataclass
class Step:
    tree: exp.Select
    target: exp.Expression
    expressions: list
    # Every output expression, aliased to a positional name.
    projections: list
    # The positional names, which `TraceQuery.matches` compares to the explained row's values.
    names: list
    # The rows of the step before grouping: its FROM, joins and WHERE, without projection.
    base: exp.Select
    # Columns of the target expression, without those of its FILTER clauses.
    columns: list
    # Columns of WHERE, join and FILTER conditions, which select contributing rows.
    conditions: list
    all_context: bool
    distinct_key: Any
    selected: exp.Expression | None
    branch_predicates: list

    @classmethod
    def analyze(cls, tracer, tree, column_index, all_context=False, distinct_key=...):
        check_supported(tree, tracer.dataset.witnesses)
        expressions = [unalias(e) for e in tree.expressions]
        if len(expressions) != len(tracer.dataset.columns):
            # Such steps publish their native query without row witnesses.
            raise Coverage(
                "Projections expanding into several columns, such as COLUMNS(...), struct.* or UNNEST of a struct, do not yet have exact provenance."
            )
        target = expressions[column_index]
        names = [f"_dp_value_{i}" for i in range(len(expressions))]
        selected, predicates = None, []
        if target.find(*CONDITIONALS) and not tree.find(exp.AggFunc, exp.Group, exp.Window):
            try:
                selected, predicates = selected_expression(tracer, target, column_index)
            except Unwitnessed:
                # Without the input occurrence (DISTINCT, no witness), cite
                # every operand of a deterministic branch, as before.
                if is_volatile(target):
                    raise
        columns, conditions = cell_columns(tracer, tree, selected if selected is not None else target)
        conditions.extend(c for p in predicates for c in p.find_all(exp.Column))
        return cls(
            tree=tree,
            target=target,
            expressions=expressions,
            projections=[e.as_(name, quoted=True) for e, name in zip(expressions, names, strict=True)],
            names=names,
            base=b.without(tree, "group", "having", "order", "limit", "offset", "distinct", "qualify"),
            columns=columns,
            conditions=conditions,
            all_context=all_context,
            distinct_key=distinct_key,
            selected=selected,
            branch_predicates=predicates,
        )

    def predicates(self):
        """WHERE, join and FILTER conditions of the target."""
        found = []
        if self.tree.args.get("where"):
            found.append(self.tree.args["where"].this)
        found.extend(join.args["on"] for join in self.tree.args.get("joins", []) if join.args.get("on"))
        found.extend(filtered.expression.this for filtered in self.target.find_all(exp.Filter))
        if self.tree.args.get("qualify"):
            found.append(self.tree.args["qualify"].this)
        return found + self.branch_predicates


class Visitor:
    """Traces the explained cell through one SQL construct."""

    kind = ""

    def __init__(self, tracer):
        self.tracer = tracer

    @staticmethod
    def accepts(step):
        raise NotImplementedError

    def visit(self, step):
        raise NotImplementedError


def group_storage(group, stored):
    """The columns holding the grouping expressions, plus the optional grouping mask."""
    keys = grouping_keys(group)
    columns = list(stored.values())
    mask = None
    if group and has_grouping_sets(group) and keys:
        if len(columns) != len(keys) + 1:
            raise OutsideCellLineage(
                "This result has no captured GROUPING_ID to distinguish subtotals from data NULLs."
            )
        mask = columns.pop()
    if len(keys) != len(columns):
        raise Coverage("The group keys have no exact captured mapping.")
    return list(zip(keys, columns, strict=True)), mask


def captured_keys(group, stored, lookup):
    """Pair active keys with their storage columns; subtotal placeholders have no input key."""
    keys, name = group_storage(group, stored)
    mask = lookup(name) if name else 0
    return [(key, column, bool(mask & mask_bit(len(keys), i))) for i, (key, column) in enumerate(keys)]
