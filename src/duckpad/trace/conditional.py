"""Resolve a scalar branch against the captured input tuple of one output cell."""

from sqlglot import exp

from ..conditional import CONDITIONALS, branch_index, branches
from ..sqlast import is_volatile, sql
from . import builders as b
from .coverage import Coverage


class Unwitnessed(Coverage):
    """A deterministic condition whose input occurrence was not captured."""


def outcome(predicate, passed):
    """The tested condition as a predicate that held on the row."""
    # IS NULL is never NULL, so COALESCE reads `a IS NULL` rather than a double negation.
    if isinstance(predicate, exp.Not) and isinstance(predicate.this, exp.Is):
        return predicate if passed else predicate.this
    if isinstance(predicate, exp.Is):
        return predicate if passed else predicate.not_()
    test = predicate.is_(exp.true())
    return test if passed else test.not_()


def selected_expression(tracer, target, index):
    predicates = []

    def recorded_column(node):
        if not isinstance(node, exp.Column):
            return node
        # A VALUES list or table function is no traced source.
        source = tracer.sources.get(node.table)
        witness = tracer.dataset.witnesses.get(node.table, {})
        if source is None or witness.get("dataset") != source.id:
            raise Unwitnessed("The branch condition needs the input occurrence of this output row.")
        row = tracer.lookup(tracer.dataset.relation, witness["column"], tracer.row)
        return (
            exp.select(b.column(node.name))
            .from_(b.table(source.relation))
            .where(b.rowid().eq(b.value(row)))
            .subquery()
        )

    def choose(node, *, root=False):
        if not isinstance(node, CONDITIONALS):
            for child in list(node.iter_expressions()):
                child.replace(choose(child))
            return node
        arms, default = branches(node)
        if any(is_volatile(p) for p, _ in arms):
            name = tracer.dataset.volatile_branches.get(str(index)) if root else None
            if name is None:
                raise Coverage("This volatile condition has no captured branch index.")
            selected = tracer.lookup(tracer.dataset.relation, name, tracer.row)
        else:
            decision = branch_index(arms).transform(recorded_column)
            selected = tracer.cursor.execute(sql(exp.select(decision))).fetchone()[0]
        if selected is None or not 0 <= selected <= len(arms):
            raise Coverage("The captured branch index is outside this expression.")
        for i, (predicate, _) in enumerate(arms[: selected + 1]):
            predicates.append(outcome(choose(predicate.copy()), i == selected))
        value = default if selected == len(arms) else arms[selected][1]
        return choose(value.copy())

    return choose(target.copy(), root=True), predicates
