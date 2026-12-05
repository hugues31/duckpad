"""Cell origins for pivot measures, unpivoted expressions and retained ROW_NUMBER winners."""

from sqlglot import exp

from ..reshape import identifier_key
from ..reshape_columns import UnpivotColumns, UnsupportedReshape, resolve_layout, unalias
from ..sqlast import sql
from . import builders as b
from .aggregate_rule import AggregateRule
from .coverage import Ambiguous, Coverage, OutsideCellLineage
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
        if len(tracer.dataset.columns) != len(spec.retained) + 1 + len(spec.values):
            raise Coverage("The UNPIVOT output does not match the captured column layout.")
        tracer.kind = "unpivot"
        label_column = tracer.dataset.columns[len(spec.retained)]["name"]
        label = tracer.lookup(tracer.dataset.relation, tracer.dataset.stored(label_column), tracer.row)
        entries = [terms for name, terms in spec.entries if name == label]
        rows.where(b.rowid("d").eq(b.value(witness_row(tracer, data))), copy=False)
        if len(entries) > 1:
            values = [
                tracer.recorded(tracer.dataset.stored(c["name"]))
                for c in tracer.dataset.columns[len(spec.retained) + 1 :]
            ]
            entries = [
                terms
                for terms in entries
                if tracer.count(
                    b.project(
                        rows.where(
                            *(
                                b.same(exp.func("cast_to_type", physical(term), stored.copy()), stored.copy())
                                for term, stored in zip(terms, values, strict=True)
                            )
                        ),
                        [b.value(1)],
                    )
                )
            ]
            if len(entries) > 1:
                raise Ambiguous("Several UNPIVOT entries emit the same label and values.")
        if not entries:
            raise Coverage("The captured UNPIVOT fields have no matching input expression.")
        terms = entries[0]
        context = Cells()
        if not spec.include_nulls:
            tracer.calculation["selection"] = [sql(b.not_null(e.copy())) for e in terms]
            context = tracer.contributions((c for e in terms for c in physical(e).find_all(exp.Column)), rows)
        if index == len(spec.retained):
            tracer.expression = sql(exp.Literal.string(label))
            tracer.calculation["operation"] = "literal"
            return Trace(context if all_context else Cells(), context)
        value = (
            exp.column(spec.retained[index], quoted=True)
            if index < len(spec.retained)
            else terms[index - len(spec.retained) - 1]
        )
        tracer.expression = sql(value)
        tracer.calculation["operation"] = "column" if isinstance(value, exp.Column) else "expression"
        return Trace(
            context if all_context else tracer.contributions(physical(value).find_all(exp.Column), rows),
            context,
        )

    domains = [tracer.dataset.pivot_labels or []]
    if len(spec.axes) > 1:
        domains = spec.discover(tracer.cursor, data.table, tracer.dataset.bindings)
    buckets = spec.labels(domains)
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
    bucket = buckets[bucket_index]
    aggregate = unalias(spec.measures[measure_index])
    name = tracer.dataset.columns[index]["name"]
    compared = [*physical(aggregate).find_all(exp.Column), *keys]
    if aggregate.find(exp.Star):
        compared.extend(tracer.first_columns())
    conditions = []
    for (axis, _), v in zip(spec.axes, bucket, strict=True):
        category, label, v = physical(axis), axis, unalias(v)
        compared.extend(category.find_all(exp.Column))
        if not isinstance(label, exp.Column) or not any(
            c["name"] == names[identifier_key(label.name)] and c["type"] == "VARCHAR" for c in data.columns
        ):
            label = exp.cast(label.copy(), "VARCHAR")
        if isinstance(v, exp.Null):
            selection.append(sql(label.is_(exp.Null())))
        else:
            text = v if isinstance(v, exp.Literal) and v.is_string else exp.cast(v.copy(), "VARCHAR")
            selection.append(sql(label.eq(text)))
        conditions.append(b.same(exp.cast(category, "VARCHAR"), exp.cast(v.copy(), "VARCHAR")))
    tracer.expression = sql(aggregate)
    tracer.calculation = {
        "operation": "expression"
        if isinstance(aggregate, exp.Sum) and not isinstance(aggregate.this, exp.Column)
        else aggregate.key,
        "selection": selection,
    }
    context = tracer.contributions(compared, rows)
    if all_context:
        return Trace(context, context)
    witness = tracer.dataset.witnesses.get(name, {})
    if isinstance(aggregate, exp.First) and witness.get("dataset") != data.id:
        raise OutsideCellLineage("This PIVOT generation has no captured winning input row for FIRST.")
    return AggregateRule(tracer).trace(
        physical(aggregate),
        rows.where(*conditions),
        context,
        stored=tracer.recorded(tracer.dataset.stored(name)),
        witness=witness.get("column"),
    )
