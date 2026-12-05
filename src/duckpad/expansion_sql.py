"""Bind DuckDB projection syntax to the public schema before adding private fields."""

from sqlglot import exp

from .reshape import identifier_key, only, plain_table
from .reshape_columns import UnsupportedReshape, bind_columns, expand_columns
from .sqlast import sql


def generator(relation):
    if isinstance(relation, exp.Unnest):
        return "unnest"
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.GenerateSeries):
        return "range" if relation.this.args.get("is_end_exclusive") else "generate_series"
    return None


def generator_fields(function):
    names = function.alias_column_names or [function.alias or generator(function)]
    offset = function.args.get("offset") or function.args.get("ordinality")
    if offset:
        name = offset.name if isinstance(offset, exp.Identifier) else "ordinality"
        return [*names, name]
    return names


def public_order(query, width):
    order = query.args.get("order")
    if order:
        expanded = []
        for term in order.expressions:
            if isinstance(term.this, exp.Var) and term.this.name.upper() == "ALL":
                for i in range(width):
                    key = term.copy()
                    key.set("this", exp.Literal.number(i + 1))
                    expanded.append(key)
            else:
                expanded.append(term)
        order.set("expressions", expanded)


def star_pattern(item):
    """`* LIKE`, `* NOT LIKE` or `* SIMILAR TO` (parsed as a full regular-expression match)."""
    return isinstance(item, (exp.Like, exp.ILike, exp.RegexpFullMatch)) and isinstance(item.this, exp.Star)


def has_selectors(tree):
    return bool(tree.find(exp.Columns)) or any(star_pattern(f) for f in tree.expressions)


def expand_selectors(items, columns, joined):
    result = []
    for item in items:
        if star_pattern(item):
            if joined or not isinstance(item.expression, exp.Literal):
                raise UnsupportedReshape("The star pattern needs a single bound input schema.")
            result.extend(exp.column(n, quoted=True) for n in bind_columns(sql(item), tuple(columns)))
            continue
        selector = item.find(exp.Columns)
        if selector is None:
            result.append(item)
            continue
        if joined or len(list(item.find_all(exp.Columns))) != 1:
            raise UnsupportedReshape("This COLUMNS projection needs a single bound selector.")
        bound = selector.copy()
        bound.set("unpack", None)
        fields = [
            exp.Column(this=exp.Identifier(this=n, quoted=True)) for n in expand_columns(bound, columns)
        ]
        if selector.args.get("unpack"):
            value = item.copy()
            slot = value.find(exp.Columns)
            parent = slot.parent
            if not isinstance(parent, exp.Func) or not parent.is_var_len_args or not fields:
                raise UnsupportedReshape("The unpacked columns need a variadic function.")
            if slot.arg_key == "this":
                parent.set("this", fields[0])
                parent.set("expressions", [*fields[1:], *parent.expressions])
            elif slot.arg_key == "expressions":
                slot.replace(fields)
            else:
                raise UnsupportedReshape("The unpacked columns have an unsupported argument position.")
            result.append(value)
        elif item is selector:
            result.extend(fields)
        elif item.alias:
            raise UnsupportedReshape("The COLUMNS alias has no bound output names.")
        else:
            # Remove the selector before copying the expression for each column.
            # A wide EXCLUDE or name list is bound only once.
            template = item.copy()
            slot = template.find(exp.Columns)
            if slot.parent is template and slot.index is None:
                key = slot.arg_key
                template.set(key, None)
                for field in fields:
                    value = template.copy() if template.args else type(template)()
                    value.set(key, field)
                    result.append(exp.Alias(this=value, alias=exp.Identifier(this=field.name, quoted=True)))
            else:
                slot.set("this", None)
                for field in fields:
                    value = template.transform(
                        lambda node, f=field: f if isinstance(node, exp.Columns) else node
                    )
                    result.append(value.as_(field.name, quoted=True, copy=False))
    return result


def scalar_columns(tree, columns, output_names):
    """Compile name selectors into a regular scalar or aggregate SELECT."""
    if not isinstance(tree, exp.Select) or tree.args.get("joins") or not has_selectors(tree):
        return tree
    source = tree.args.get("from_")
    if not source or not plain_table(source.this) or tree.find(exp.Subquery, exp.With):
        return tree
    query = tree.copy()
    fields = expand_selectors(query.expressions, columns, False)
    if output_names and len(fields) == len(output_names):
        fields = [
            f if f.alias_or_name == n else f.unalias().as_(n, quoted=True, copy=False)
            for f, n in zip(fields, output_names, strict=True)
        ]
    query.set("expressions", fields)
    public_order(query, len(output_names or fields))
    return query


def split_expansion(tree, schema):
    """Move a table expansion before the consuming join, predicate or aggregate."""
    source = tree.args.get("from_")
    joins = tree.args.get("joins") or []
    if not source or len(joins) != 1 or not only(joins[0], "this", "on", "kind"):
        return None
    join = joins[0]
    if generator(source.this) and plain_table(join.this) and join.args.get("on"):
        inner = exp.select("*").from_(source.this.copy())
        return inner, source.this, tree.copy(), generator_fields(source.this)
    if not (
        plain_table(source.this)
        and source.this.name in schema
        and generator(join.this)
        and join.kind in ("", "CROSS", "INNER")
        and (tree.args.get("group") or tree.args.get("where") or join.args.get("on"))
    ):
        return None
    predicate = join.args.get("on")
    if isinstance(predicate, exp.Boolean) and predicate.this:
        predicate = None
    if not (tree.args.get("group") or tree.args.get("where") or predicate):
        return None
    base = source.this
    if not join.this.alias:
        return None
    names = list(schema[base.name])
    extra = generator_fields(join.this)
    if len({identifier_key(n) for n in names + extra}) != len(names) + len(extra):
        return None
    outer = tree.copy()
    outer.set("joins", None)
    if predicate is not None:
        outer = outer.where(predicate.copy())
    for col in outer.find_all(exp.Column):
        if col.table in (base.alias_or_name, join.this.alias):
            if col.is_star:
                return None
            col.set("table", None)
    # Keep only fields consumed downstream. A public star (including COUNT(*))
    # retains the original layout. Whole-row values must keep their input shape.
    refs = {identifier_key(c.name) for c in outer.find_all(exp.Column)}
    owners = {identifier_key(base.alias_or_name), identifier_key(join.this.alias)}
    if refs & (owners - {identifier_key(n) for n in names + extra}):
        return None
    if not outer.find(exp.Star, exp.Columns, exp.PositionalColumn):
        names = [n for n in names if identifier_key(n) in refs]
        extra = [n for n in extra if identifier_key(n) in refs]
        if not (names or extra):
            extra = generator_fields(join.this)[:1]
    inner = exp.select(
        *(exp.column(n, table=base.alias_or_name, quoted=True) for n in names),
        *(exp.column(n, table=join.this.alias, quoted=True) for n in extra),
    ).from_(base.copy())
    inner.set("joins", [exp.Join(this=join.this.copy(), kind="CROSS")])
    return inner, base, outer, names + extra


def compiled_columns(tree, dependencies, output):
    if not has_selectors(tree) or not (source := tree.args.get("from_")):
        return tree
    data = dependencies.get(source.this.name)
    if data is None:
        return tree
    return scalar_columns(tree, [c["name"] for c in data.columns], [c["name"] for c in output])


def trace_columns(tree, inputs, data):
    compiled = compiled_columns(tree, inputs, data.columns)
    if compiled is tree:
        return tree
    # Older selector projections kept their input row under a fixed alias.
    source = tree.args.get("from_")
    if source and source.this.alias_or_name not in data.witnesses and "input" in data.witnesses:
        return tree
    if not data.witnesses and not tree.find(exp.AggFunc, exp.Group):
        raise UnsupportedReshape("This selector has no captured input row for the selected occurrence.")
    return compiled
