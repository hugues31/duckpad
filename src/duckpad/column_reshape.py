"""Express reshape column dependencies as projections over the original SQL scopes."""

from sqlglot import exp

from .reshape import plain_table, star_select
from .reshape_columns import UnpivotColumns, UnsupportedReshape, layout, unalias
from .sqlast import sql


class MissingPivotSchema(UnsupportedReshape):
    """Dynamic categories must be discovered by an execution."""


def source_query(source, operation):
    relation = source.copy()
    relation.set("pivots", None)
    query = exp.select("*").from_(relation)
    # Only preceding CTE definitions are visible inside a CTE. Keep inner names
    # local instead of substituting identifiers across shadowing scopes.
    current = operation
    while current is not None:
        with_ = current.args.get("with_")
        if with_:
            if with_.args.get("recursive") or query.args.get("with_"):
                raise UnsupportedReshape("Nested or recursive WITH scopes are ambiguous here.")
            visible = []
            for cte in with_.expressions:
                if any(node is operation for node in cte.walk()):
                    break
                visible.append(cte.copy())
            if visible:
                query.set("with_", exp.With(expressions=visible))
        current = current.parent
    return query, relation


def project_reshape(tree, schema, analyze, output_names, captured):
    operations = list(tree.find_all(exp.Pivot))
    for op in reversed(operations):
        simple = op.this is not None
        source = op.this if simple else op.parent
        if not simple and len(source.args.get("pivots", [])) != 1:
            raise UnsupportedReshape("Chained reshapes need separate captured column layouts.")
        input_query, relation = source_query(source, op)
        if plain_table(relation) and relation.name in schema and not input_query.args.get("with_"):
            # Regex selectors are case-sensitive; use the native spelling from the input schema.
            columns = list(schema[relation.name])
        else:
            columns = [c["name"] for c in analyze(sql(input_query), schema)]
        spec = layout(op, columns)
        if isinstance(spec, UnpivotColumns):
            query = None
            for name, terms in spec.entries:
                fields: list[exp.Expr] = [exp.column(n, quoted=True) for n in spec.retained]
                fields.extend(
                    [
                        exp.Literal.string(name).as_(spec.label, quoted=True),
                        *(v.copy().as_(n, quoted=True) for v, n in zip(terms, spec.values, strict=True)),
                    ]
                )
                arm = exp.select(*fields).from_(relation.copy())
                if not spec.include_nulls:
                    arm = arm.where(*(v.copy().is_(exp.Null()).not_() for v in terms))
                query = arm if query is None else query.union(arm, distinct=False)
        else:
            pivot_fields: list[exp.Expr] = [exp.column(n, quoted=True) for n in spec.groups]
            buckets = spec.labels()
            direct = op is tree or (
                star_select(tree, "order", "limit", "offset") and tree.args["from_"].this is source
            )
            names = output_names if direct else None
            if captured and len(operations) == 1:
                names = captured["names"]
            if not buckets:
                if len(operations) != 1 or not captured:
                    raise MissingPivotSchema
                if len(spec.axes) == 1:
                    buckets = spec.labels([captured["labels"]])
                else:
                    # Each measure has the same column dependencies at every category tuple.
                    # Symbolic axis labels keep the static predicate parameterized without reading data.
                    count = (len(captured["names"]) - len(pivot_fields)) // len(spec.measures)
                    buckets = [
                        tuple(exp.Placeholder(this=f"pivot_{i}_axis_{j}") for j in range(len(spec.axes)))
                        for i in range(count)
                    ]
            if names and len(names) != len(pivot_fields) + len(buckets) * len(spec.measures):
                raise UnsupportedReshape("The PIVOT output schema has changed.")
            for bucket in buckets:
                for measure in spec.measures:
                    agg = unalias(measure)
                    if names:
                        name = names[len(pivot_fields)]
                    else:
                        name = "_".join(v.alias or unalias(v).name for v in bucket)
                        if measure.alias:
                            name += "_" + measure.alias
                        elif len(spec.measures) > 1:
                            raise UnsupportedReshape("The generated measure names need a captured schema.")
                    predicate = exp.and_(
                        *(
                            exp.NullSafeEQ(
                                this=exp.cast(axis.copy(), "VARCHAR"),
                                expression=exp.cast(unalias(v).copy(), "VARCHAR"),
                            )
                            for (axis, _), v in zip(spec.axes, bucket, strict=True)
                        )
                    )
                    value = exp.Filter(this=agg.copy(), expression=exp.Where(this=predicate))
                    pivot_fields.append(value.as_(name, quoted=True))
            query = exp.select(*pivot_fields).from_(relation)
            if spec.groups:
                query = query.group_by(*(exp.column(n, quoted=True) for n in spec.groups))
        if query is None:
            raise UnsupportedReshape("The reshape has no value fields.")
        if simple:
            if with_ := op.args.get("with_"):
                query.set("with_", with_.copy())
            if op is tree:
                tree = query
            else:
                op.replace(query)
        else:
            source.replace(query.subquery(op.alias or source.alias_or_name or "reshaped"))
    return tree
