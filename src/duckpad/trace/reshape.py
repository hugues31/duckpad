"""Cell origins for pivot measures, unpivoted expressions and retained ROW_NUMBER winners."""

from sqlglot import exp

from ..reshape import identifier_key
from ..reshape_columns import UnpivotColumns, UnsupportedReshape, resolve_layout, unalias
from ..sqlast import sql
from . import builders as b
from .coverage import Coverage, OutsideCellLineage
from .describe import selected_value
from .step import Cells, Trace


def input_rows(tracer, table):
    data = tracer.context.datasets.get(table.name)
    if data is None:
        raise Coverage("The materialized input for this operation is unavailable.")
    tracer.sources["d"] = data
    rows = exp.select("*").from_(b.table(data.relation, "d"))
    return data, rows


def source_names(data):
    return {identifier_key(c["name"]): c["name"] for c in data.columns}


def witness_row(tracer, data):
    for witness in tracer.dataset.witnesses.values():
        if witness["dataset"] == data.id:
            return tracer.lookup(tracer.dataset.relation, witness["column"], tracer.row)
    raise OutsideCellLineage("This generation has no captured input row for the selected occurrence.")


def deduplicate(tracer, tree, window, index, all_context):
    data, rows = input_rows(tracer, tree.args["from_"].this)
    names = source_names(data)
    name = tracer.dataset.columns[index]["name"]
    tracer.kind, tracer.expression = "filter", sql(b.column(name))
    tracer.calculation = {"operation": "column", "selection": [sql(tree.args["qualify"])]}
    winner = rows.where(b.rowid("d").eq(b.value(witness_row(tracer, data))))
    contributions = tracer.contributions([b.column(data.stored(name), "d")], winner)
    for key in window.args["partition_by"]:
        key_name = names[identifier_key(key.name)]
        rows.where(
            b.same(b.column(data.stored(key_name), "d"), tracer.recorded(tracer.dataset.stored(key_name))),
            copy=False,
        )
    compared = [
        b.column(data.stored(names[identifier_key(c.name)]), "d") for c in window.find_all(exp.Column)
    ]
    context = tracer.contributions(compared, rows)
    return Trace(context if all_context else contributions, context)


def reshape(tracer, shape, index, all_context):
    try:
        data, spec = resolve_layout(shape, tracer.context.datasets)
    except (UnsupportedReshape, KeyError) as error:
        raise Coverage(str(error)) from error
    tracer.sources["d"] = data
    rows = exp.select("*").from_(b.table(data.relation, "d"))
    names = source_names(data)

    def physical(expression):
        return expression.transform(
            lambda e: (
                b.column(data.stored(names[identifier_key(e.name)]), "d") if isinstance(e, exp.Column) else e
            )
        )

    if isinstance(spec, UnpivotColumns):
        if len(tracer.dataset.columns) != len(spec.retained) + 2:
            raise Coverage("The UNPIVOT output does not match the captured column layout.")
        tracer.kind = "unpivot"
        label_column = tracer.dataset.columns[len(spec.retained)]["name"]
        label = tracer.lookup(tracer.dataset.relation, tracer.dataset.stored(label_column), tracer.row)
        if label not in spec.entries:
            raise Coverage("The captured UNPIVOT label has no matching input expression.")
        entry = spec.entries[label]
        rows.where(b.rowid("d").eq(b.value(witness_row(tracer, data))), copy=False)
        context = Cells()
        if not spec.include_nulls:
            tracer.calculation["selection"] = [sql(b.not_null(entry.copy()))]
            context = tracer.contributions(physical(entry).find_all(exp.Column), rows)
        if index == len(spec.retained):
            tracer.expression = sql(exp.Literal.string(label))
            tracer.calculation["operation"] = "literal"
            return Trace(context if all_context else Cells(), context)
        value = exp.column(spec.retained[index], quoted=True) if index < len(spec.retained) else entry
        tracer.expression = sql(value)
        tracer.calculation["operation"] = "column" if isinstance(value, exp.Column) else "expression"
        return Trace(
            context if all_context else tracer.contributions(physical(value).find_all(exp.Column), rows),
            context,
        )

    buckets = spec.buckets or [exp.Literal.string(v) for v in tracer.dataset.pivot_labels or []]
    if len(spec.groups) + len(buckets) * len(spec.measures) != len(tracer.dataset.columns):
        raise OutsideCellLineage("The category labels of this PIVOT generation were not captured.")
    selection, keys = [], []
    for position, group in enumerate(spec.groups):
        stored = tracer.dataset.stored(tracer.dataset.columns[position]["name"])
        selection.extend(
            selected_value(exp.column(group), tracer.lookup(tracer.dataset.relation, stored, tracer.row))
        )
        key = physical(exp.column(group))
        keys.append(key)
        rows.where(b.same(key.copy(), tracer.recorded(stored)), copy=False)
    tracer.kind = "pivot"
    if index < len(keys):
        tracer.expression = spec.groups[index]
        tracer.calculation = {"operation": "column", "selection": selection}
        return Trace(tracer.contributions([keys[index]], rows), Cells())

    bucket_index, measure_index = divmod(index - len(keys), len(spec.measures))
    bucket = unalias(buckets[bucket_index])
    aggregate = unalias(spec.measures[measure_index])
    name = tracer.dataset.columns[index]["name"]
    argument = aggregate.this
    order = argument if isinstance(argument, exp.Order) else None
    value = physical(argument.this if order else argument)
    operands = list(value.find_all(exp.Column))
    if isinstance(value, exp.Star):
        operands = tracer.first_columns()
    category = physical(spec.category)
    label = spec.category
    if not isinstance(label, exp.Column) or not any(
        c["name"] == names[identifier_key(label.name)] and c["type"] == "VARCHAR" for c in data.columns
    ):
        label = exp.cast(label.copy(), "VARCHAR")
    if isinstance(bucket, exp.Null):
        selection.append(sql(label.is_(exp.Null())))
    else:
        text = (
            bucket
            if isinstance(bucket, exp.Literal) and bucket.is_string
            else exp.cast(bucket.copy(), "VARCHAR")
        )
        selection.append(sql(label.eq(text)))
    tracer.expression = sql(aggregate)
    tracer.calculation = {
        "operation": "expression"
        if isinstance(aggregate, exp.Sum) and not isinstance(value, exp.Column)
        else aggregate.key,
        "selection": selection,
    }
    compared = [*category.find_all(exp.Column), *operands, *keys]
    if order:
        compared.extend(c for o in order.expressions for c in physical(o).find_all(exp.Column))
    context = tracer.contributions(compared, rows)
    rows.where(b.same(exp.cast(category, "VARCHAR"), exp.cast(bucket.copy(), "VARCHAR")), copy=False)
    if isinstance(aggregate, exp.First):
        witness = tracer.dataset.witnesses.get(name)
        if not witness or witness["dataset"] != data.id:
            raise OutsideCellLineage("This PIVOT generation has no captured winning input row for FIRST.")
        rows.where(b.rowid("d").eq(tracer.recorded(witness["column"])), copy=False)
    elif not isinstance(value, exp.Star):
        rows.where(b.not_null(value.copy()), copy=False)
        if isinstance(aggregate, (exp.Min, exp.Max)):
            rows.where(b.same(value.copy(), tracer.recorded(tracer.dataset.stored(name))), copy=False)
    return Trace(context if all_context else tracer.contributions(operands, rows), context)
