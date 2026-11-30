"""Cell origins for explicit pivots, unpivots and retained ROW_NUMBER winners."""

from sqlglot import exp

from ..reshape import identifier_key, only, plain_table, simple_column
from ..sqlast import sql
from . import builders as b
from .coverage import Coverage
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
    raise Coverage("This generation has no captured input row for the selected occurrence.")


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


def pivot(tracer, source, pivot, index, all_context):
    unsupported = "Cell lineage supports an explicit pivot over input columns with one SUM, AVG, MIN, MAX or COUNT measure."
    if isinstance(source, exp.Subquery):
        inner = source.this
        if (
            not isinstance(inner, exp.Select)
            or not only(inner, "from_", "expressions")
            or not inner.args.get("from_")
        ):
            raise Coverage(unsupported)
        table = inner.args["from_"].this
        if not plain_table(table) or not all(simple_column(e) for e in inner.expressions):
            raise Coverage(unsupported)
        selected = [e.name for e in inner.expressions]
    elif isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        table, selected = source, None
    else:
        raise Coverage(unsupported)
    data, rows = input_rows(tracer, table)
    names = source_names(data)
    fields = pivot.args.get("fields") or []
    if (
        len(fields) != 1
        or not isinstance(fields[0], exp.In)
        or not simple_column(fields[0].this)
        or len(pivot.expressions) != 1
    ):
        raise Coverage(unsupported)
    field, aggregate = fields[0], pivot.expressions[0]
    if (
        not isinstance(aggregate, (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Count))
        or not simple_column(aggregate.this)
        or not only(aggregate, "this", "big_int")
    ):
        raise Coverage(unsupported)
    if not field.expressions or not all(isinstance(e, exp.Literal) for e in field.expressions):
        raise Coverage(unsupported)
    category = names[identifier_key(field.this.name)]
    measure = names[identifier_key(aggregate.this.name)]
    selected = [names[identifier_key(n)] for n in selected] if selected is not None else list(names.values())
    groups = [n for n in selected if n not in (category, measure)]
    if len(set(selected)) != len(selected) or len(groups) + len(field.expressions) != len(
        tracer.dataset.columns
    ):
        raise Coverage(unsupported)
    selection = []
    for position, group in enumerate(groups):
        output = tracer.dataset.columns[position]["name"]
        stored = tracer.dataset.stored(output)
        selection.extend(
            selected_value(exp.column(group), tracer.lookup(tracer.dataset.relation, stored, tracer.row))
        )
        rows.where(
            b.same(b.column(data.stored(group), "d"), tracer.recorded(stored)),
            copy=False,
        )
    tracer.kind = "pivot"
    if index < len(groups):
        tracer.expression = groups[index]
        tracer.calculation = {"operation": "column", "selection": selection}
        cells = tracer.contributions([b.column(data.stored(groups[index]), "d")], rows)
        return Trace(cells, Cells())
    bucket = field.expressions[index - len(groups)]
    key, value = b.column(data.stored(category), "d"), b.column(data.stored(measure), "d")
    tracer.expression = sql(aggregate)
    category_type = next(c["type"] for c in data.columns if c["name"] == category)
    label = field.this if category_type == "VARCHAR" else exp.cast(field.this, "VARCHAR")
    selection.append(sql(label.eq(bucket if bucket.is_string else exp.cast(bucket, "VARCHAR"))))
    tracer.calculation = {"operation": aggregate.key, "selection": selection}
    context = tracer.contributions([key, value, *(b.column(data.stored(g), "d") for g in groups)], rows)
    # DuckDB compares pivot labels as text (e.g. integer 1 matches '1', not '01').
    rows.where(
        b.same(exp.cast(key.copy(), "VARCHAR"), exp.cast(bucket.copy(), "VARCHAR")),
        b.not_null(value.copy()),
        copy=False,
    )
    if isinstance(aggregate, (exp.Min, exp.Max)):
        output = tracer.dataset.columns[index]["name"]
        rows.where(b.same(value.copy(), tracer.recorded(tracer.dataset.stored(output))), copy=False)
    return Trace(context if all_context else tracer.contributions([value], rows), context)


def unpivot(tracer, table, pivot, index):
    unsupported = "Cell lineage supports UNPIVOT of an explicit column list into one name and one value."
    fields = pivot.args.get("fields") or []
    if not isinstance(table, exp.Table) or len(fields) != 1 or len(pivot.expressions) != 1:
        raise Coverage(unsupported)
    field = fields[0]
    if not isinstance(field.this, exp.Identifier) or not all(simple_column(e) for e in field.expressions):
        raise Coverage(unsupported)
    data, rows = input_rows(tracer, table)
    names = source_names(data)
    unpivoted = {identifier_key(e.name) for e in field.expressions}
    retained = [n for k, n in names.items() if k not in unpivoted]
    if len(tracer.dataset.columns) != len(retained) + 2 or pivot.args.get("value_columns_first"):
        raise Coverage(unsupported)
    tracer.kind = "unpivot"
    name_column = tracer.dataset.columns[len(retained)]["name"]
    label = tracer.lookup(tracer.dataset.relation, tracer.dataset.stored(name_column), tracer.row)
    if identifier_key(label) not in unpivoted:
        raise Coverage(unsupported)
    tracer.expression = sql(exp.Literal.string(label))
    if index == len(retained):
        tracer.calculation = {"operation": "literal"}
        return Trace(Cells(), Cells())  # The output label names a column in the SQL definition.
    name = retained[index] if index < len(retained) else names[identifier_key(label)]
    tracer.expression = sql(b.column(name))
    tracer.calculation = {"operation": "column"}
    rows.where(b.rowid("d").eq(b.value(witness_row(tracer, data))), copy=False)
    return Trace(tracer.contributions([b.column(data.stored(name), "d")], rows), Cells())
