"""SQLGlot helpers shared by materialization planning and lineage tracing."""

import re

from sqlglot import exp

from .sql_groups import LineageDuckDB, grouping_terms

VOLATILE_FUNCTIONS = (
    exp.Rand,
    exp.Uuid,
    exp.CurrentTimestamp,
    exp.CurrentDate,
    exp.CurrentTime,
    exp.Localtime,
    exp.Localtimestamp,
)
VOLATILE_NAMES = {
    "now",
    "transaction_timestamp",
    "get_current_timestamp",
    "current_localtime",
    "uuidv4",
    "uuidv7",
}
# Scalar macros that DuckDB expands into UNNEST: an input row yields zero or
# several output rows, produced above the projection that names them.
EXPANDING_MACROS = {"generate_subscripts", "regexp_split_to_table"}
# A comment on a literal that holds a project variable's bound value, naming the variable.
VARIABLE_LABEL = "duckpad-variable:"
LABEL_COMMENT = re.compile(r"\s*/\* " + re.escape(VARIABLE_LABEL) + r"(\w+(?:\.\w+)*) \*/")


def sql(expression):
    return expression.sql(dialect=LineageDuckDB)


def nested_reads(tree, *kinds):
    """Nested queries of the given kinds that read a relation, unlike `(SELECT 7)`.

    `ARRAY(SELECT ...)` holds its query without a Subquery node and counts as one.
    """
    if exp.Subquery in kinds:
        kinds = (*kinds, exp.Array, exp.All)
    return [
        node
        for node in tree.find_all(*kinds)
        if node.find(exp.Table)
        and (not isinstance(node, exp.Array) or any(isinstance(e, exp.Query) for e in node.expressions))
    ]


def labeled(expression, name):
    """Mark an expression as the value of a project variable; `explained` shows the name."""
    expression.add_comments([VARIABLE_LABEL + name])
    return expression


def explained(expression):
    """SQL for explanations: a project variable's value is followed by its name, as `900 (threshold)`."""
    return LABEL_COMMENT.sub(r" (\1)", sql(expression))


def volatile_call(node):
    return isinstance(node, VOLATILE_FUNCTIONS) or (
        isinstance(node, exp.Anonymous) and node.name.lower() in VOLATILE_NAMES
    )


def has_expanding_macro(tree):
    return any(f.name.lower() in EXPANDING_MACROS for f in tree.find_all(exp.Anonymous))


def is_volatile(tree):
    return any(map(volatile_call, tree.walk()))


def has_filtering_join(tree):
    """Whether a SEMI or ANTI join selects rows without contributing columns."""
    return any(join.args.get("kind") in ("SEMI", "ANTI") for join in tree.find_all(exp.Join))


def has_grouping_sets(group):
    """Whether a GROUP BY clause uses GROUPING SETS, CUBE or ROLLUP."""
    return group.find(exp.GroupingSets, exp.Cube, exp.Rollup) is not None


def expand_group_by_all(tree):
    """Make implicit grouping keys explicit after qualification has expanded stars.

    DuckDB groups nonaggregate projections that reference input columns. Constants
    do not create groups. Tracing must freeze these keys before replacing projections.
    """
    for select in tree.find_all(exp.Select):
        group = select.args.get("group")
        if group and has_grouping_sets(group):
            for term in grouping_terms(group):
                if (
                    isinstance(term, exp.Literal)
                    and term.is_int
                    and 1 <= int(term.this) <= len(select.expressions)
                ):
                    value = select.expressions[int(term.this) - 1]
                    value = value.this if isinstance(value, exp.Alias) else value
                    if not (isinstance(value, exp.Literal) and value.is_int):
                        term.replace(value.copy())
        if group is None or not group.args.get("all"):
            continue
        keys = []
        for projection in select.expressions:
            expression = projection.this if isinstance(projection, exp.Alias) else projection
            if expression.find(exp.Column) and not expression.find(exp.AggFunc, exp.Window, exp.Subquery):
                keys.append(expression.copy())
        select.set("group", exp.Group(expressions=keys) if keys else None)
    return tree
