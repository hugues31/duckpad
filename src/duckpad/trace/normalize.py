"""Rewrite one SQL step into a single SELECT or set operation over materialized relations.

CTEs, derived tables and the grouped stage of a grouped window become their own
explainable relations. The remaining SELECT is qualified and reads physical storage.
"""

from sqlglot import exp

from ..expansion_sql import trace_columns
from ..materialize import outer_aggregates
from ..projection import expanding, generated_draws
from ..reshape import dedup_window, reshape_input
from ..reshape_columns import UnsupportedReshape
from ..sql_groups import parse_query
from ..sql_subqueries import constant_recursion
from ..sql_windows import qualify_query
from ..sqlast import VARIABLE_LABEL, expand_group_by_all, is_volatile, labeled, nested_reads, sql
from ..volatile import draw_sum, scalar_projection
from . import builders as b
from .coverage import Coverage, OutsideCellLineage, metadata_rows
from .step import check_supported


def normalize(tracer, dataset):
    tree = parse(dataset)
    if not dataset.dependencies and constant_recursion(tree):
        return tree
    if tree.find(exp.Pivot):
        if reshape_input(tree):
            return tree
        raise Coverage("Cell lineage for composed or dynamic pivot and unpivot queries is not yet supported.")
    try:
        tree = trace_columns(tree, tracer.context.datasets, dataset)
    except UnsupportedReshape as error:
        raise Coverage(str(error)) from error
    if expanding(tree) or dedup_window(tree) is not None:
        return tree
    tree = materialize_ctes(tracer, tree, dataset)
    materialize_derived_tables(tracer, tree, dataset)
    if isinstance(tree, exp.SetOperation):
        return tree
    if any(w.get("nested") for w in dataset.witnesses.values()):
        return tracer.bind(qualify_columns(tree, tracer.context.datasets))
    if nested_reads(tree, exp.Subquery, exp.Exists):
        raise Coverage("This subquery has no captured mapping between its inner and outer occurrences.")
    check_supported(tree, dataset.witnesses)
    return resolve(tracer, tree, dataset)


def resolve(tracer, tree, owner):
    """Qualify a SELECT, give its grouped window input its own relation, and bind its sources."""
    tree = qualify_columns(tree, tracer.context.datasets)
    stage = grouped_stage(tree)
    if stage:
        return resolve(tracer, split_grouped_window(tracer, tree, owner, stage), owner)
    return tracer.bind(tree)


def parse(dataset):
    tree = parse_query(dataset.set_query or dataset.query)
    if metadata_rows(tree):
        raise OutsideCellLineage("DESCRIBE returns schema metadata without source cells.")
    if tree.find(exp.TableSample) and (not dataset.witnesses or tree.find(exp.Window, exp.AggFunc)):
        raise Coverage("This sample needs the input occurrences selected during execution.")
    if is_volatile(tree) and not (
        dataset.volatile_values
        or generated_draws(tree)
        or (draw_sum(tree) and (not tree.args.get("group") or dataset.groups))
    ):
        reason = OutsideCellLineage if scalar_projection(tree) else Coverage
        raise reason(
            "Volatile expressions need their original values and input rows. This execution did not capture them."
        )
    tree = tree.transform(lambda e: bound_value(e, dataset))
    for literal in list(tree.find_all(exp.Literal)):
        # A date variable is cast like a date parameter: label the date rather than its text.
        if isinstance(literal.parent, exp.Cast) and any(
            comment.startswith(VARIABLE_LABEL) for comment in literal.comments or ()
        ):
            literal.parent.add_comments(literal.comments)
            literal.comments = None
    return tree


def bound_value(expression, dataset):
    """A placeholder's bound value as a literal, labeled when it holds a project variable."""
    if not isinstance(expression, exp.Placeholder) or expression.name not in dataset.bindings:
        return expression
    value = exp.convert(dataset.bindings[expression.name])
    name = dataset.labels.get(expression.name)
    return labeled(value, name) if name else value


def rename_tables(expression, tables):
    """Read the given relations instead of the named tables, keeping their aliases."""

    def rename(node):
        if isinstance(node, exp.Table) and node.name in tables and tables[node.name] != node.name:
            original = node.this
            node.set("this", exp.to_identifier(tables[node.name], quoted=True))
            if not node.args.get("alias"):
                node.set("alias", exp.TableAlias(this=original))
        return node

    return expression.transform(rename)


def materialize_ctes(tracer, tree, owner):
    with_ = tree.args.get("with_")
    if not with_:
        return tree
    if with_.args.get("recursive"):
        raise Coverage(
            "Recursive CTE lineage requires the captured occurrences of each iteration. This generation has no exact mapping."
        )
    tables = {}
    for cte in with_.expressions:
        if cte.alias_column_names:
            raise Coverage("This CTE has no captured mapping for its renamed columns.")
        data = tracer.virtual(rename_tables(cte.this.copy(), tables), owner, cte.alias)
        tables[cte.alias] = data.table
    tree.set("with_", None)
    return rename_tables(tree, tables)


def materialize_derived_tables(tracer, tree, owner):
    """Materialize derived tables separately, preserving their own explainable query."""
    for subquery in list(tree.find_all(exp.Subquery)):
        if isinstance(subquery.parent, (exp.From, exp.Join)):
            if subquery.alias_column_names:
                raise Coverage("This derived table has no captured mapping for its renamed columns.")
            data = tracer.virtual(subquery.this, owner, subquery.alias_or_name or "subquery")
            subquery.replace(
                exp.alias_(exp.to_table(data.table), subquery.alias_or_name or data.table, table=True)
            )


def qualify_columns(tree, datasets):
    schema = {}
    for table in tree.find_all(exp.Table):
        data = datasets.get(table.name)
        if data is None:
            raise Coverage("A SQL relation is not an available materialized dependency.")
        schema[table.name] = {c["name"]: c["type"] for c in data.columns}
    try:
        return expand_group_by_all(qualify_query(tree, schema))
    except Exception as error:
        raise Coverage("The input columns of this SQL step could not be resolved for lineage.") from error


def grouped_stage(tree):
    """Group keys and aggregates a window reads, by SQL, when the SELECT groups rows.

    SQL evaluates grouped aggregates before windows. That stage gets its own
    explainable relation instead of replaying a window over raw rows.
    """
    if not tree.find(exp.Window):
        return {}
    aggregates = outer_aggregates(tree)
    nested = [
        a for a in tree.find_all(exp.AggFunc) if a.find_ancestor(exp.Window) and a.find_ancestor(exp.AggFunc)
    ]
    group = tree.args.get("group")
    if not (group or aggregates or nested):
        return {}
    keys = group.expressions if group else []
    return {sql(e): e for e in [*keys, *aggregates, *nested]}


def split_grouped_window(tracer, tree, owner, stage):
    """The windows of a grouped SELECT, over a relation holding its group keys and aggregates."""
    names = {key: f"_dp_group_value_{i}" for i, key in enumerate(stage)}
    inner = b.without(tree, "order", "limit", "offset", "distinct", "qualify")
    inner.set("expressions", [e.copy().as_(names[key]) for key, e in stage.items()])
    data = tracer.virtual(inner, owner, "grouped_window_input")
    keys = tree.args["group"].expressions if tree.args.get("group") else []
    if len(keys) == len(owner.groups):
        tracer.grouped_keys[data.table] = [
            (names[sql(key)], hidden) for key, hidden in zip(keys, owner.groups.values(), strict=True)
        ]
    outer = b.without(tree, "group", "having", "where", "joins")
    outer.set("from_", exp.From(this=exp.to_table(data.table)))
    return outer.transform(lambda e: exp.column(names[sql(e)]) if sql(e) in names else e)
