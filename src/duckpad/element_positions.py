"""Align DuckDB's zipped UNNEST outputs with their input list elements."""

import sqlglot
from sqlglot import exp

from .conditional import CONDITIONALS, branch_index, branches
from .reshape_columns import UnsupportedReshape
from .sqlast import sql
from .util import qi, uid


def positioned(layout):
    lists = [e for kind, e in layout.selection if kind == "expansion" and isinstance(e, exp.Explode)]
    if len(lists) > 1 or any(e.expressions or differing_elements(e.this) for e in lists):
        return lists
    return []


def list_parts(arg):
    if isinstance(arg, exp.ArrayConcat):
        return [arg.this, *arg.expressions]
    if isinstance(arg, exp.DPipe):
        return [arg.this, arg.expression]
    if isinstance(arg, exp.ArrayAppend):
        return [arg.this, exp.Array(expressions=[arg.expression.copy()])]
    if isinstance(arg, exp.ArrayPrepend):
        return [exp.Array(expressions=[arg.expression.copy()]), arg.this]
    return []


def differing_elements(arg):
    parts = arg.expressions if isinstance(arg, exp.Array) else list_parts(arg)
    origins = {frozenset(c.name for c in e.find_all(exp.Column)) for e in parts}
    return (
        len(origins) > 1
        or any(len(refs) > 1 for refs in origins)
        or any(differing_elements(part) for part in parts)
    )


def identifiable_list(arg):
    if isinstance(arg, exp.Array) or len({c.name for c in arg.find_all(exp.Column)}) <= 1:
        return True
    parts = list_parts(arg)
    return bool(parts) and all(identifiable_list(part) for part in parts)


def list_depth(dtype):
    depth = 0
    while dtype.endswith("[]"):
        dtype = dtype[:-2]
        depth += 1
    if not depth or dtype.startswith(("STRUCT(", "MAP(")):
        raise UnsupportedReshape("The nested expansion needs scalar list leaves.")
    return depth


def lengths(cursor, inputs, lists, bindings, augmented):
    sizes = []
    for value in lists:
        arg = sql(value.this)
        if value.expressions:
            option = value.expressions[0]
            if not (
                len(lists) == len(value.expressions) == 1
                and isinstance(option, exp.PropertyEQ)
                and option.this.name.lower() == "recursive"
                and option.expression == exp.true()
            ):
                raise UnsupportedReshape("Only a single fully recursive list has a captured path.")
            dtype = cursor.execute(f"DESCRIBE SELECT {arg} FROM {inputs}", bindings).fetchone()[1]
            native = next(augmented.find_all(exp.Explode))
            native.set("expressions", [])
            for _ in range(list_depth(dtype) - 1):
                native.set("this", exp.Flatten(this=native.this.copy()))
                arg = f"flatten({arg})"
        sizes.append(f"coalesce(len({arg}), 0)")
    return sizes[0] if len(sizes) == 1 else f"greatest({', '.join(sizes)})"


def capture_position(cursor, augmented, layout, data, witness, bindings):
    lists = positioned(layout)
    if not lists:
        return
    params = {p.name: bindings[p.name] for e in lists for p in e.find_all(exp.Placeholder)}
    size = lengths(cursor, qi(data.table), lists, params, augmented)
    maximum = cursor.execute(f"SELECT coalesce(max({size}), 0) FROM {qi(data.table)}", params).fetchone()[0]
    width = "SMALLINT" if maximum <= 32767 else "INTEGER"
    name = uid("__dp_position_")
    joins = augmented.args.get("joins")
    if joins:
        function = joins[0].this
        if not isinstance(function, exp.Unnest):
            raise UnsupportedReshape("The expansion has no element ordinality.")
        offset = function.args.get("offset")
        if not offset:
            if any(not c.table and c.name == function.alias for c in augmented.find_all(exp.Column)):
                raise UnsupportedReshape("The generated row must keep its original field layout.")
            for field in augmented.expressions:
                if isinstance(field, exp.Star):
                    field.append("except_", exp.column(name, quoted=True))
                elif isinstance(field, exp.Column) and field.is_star and field.table == function.alias:
                    field.this.append("except_", exp.column(name, quoted=True))
            function.set("offset", exp.to_identifier(name, quoted=True))
        value = exp.column(
            offset.name if isinstance(offset, exp.Identifier) else ("ordinality" if offset else name),
            table=function.alias,
            quoted=True,
        )
    else:
        # Construct the ordinal vector once. Slicing it to each row's longest
        # list preserves native zip order and never introduces a row of its own.
        ordinals = (
            f"(SELECT list(CAST(pos AS {width}) ORDER BY pos) FROM range({maximum}) WITH ORDINALITY t(i,pos))"
        )
        value = sqlglot.parse_one(f"UNNEST(list_slice({ordinals}, 1, {size}))", read="duckdb")
    augmented.append("expressions", exp.cast(value, width).as_(name, quoted=True))
    witness["position"] = name


def nested_path(sizes, ordinal):
    """Descend through child lengths without fetching leaf values from DuckDB."""
    if isinstance(sizes, int):
        return (ordinal,) if ordinal <= sizes else None
    for index, child in enumerate(sizes or (), 1):
        count = leaf_count(child)
        if ordinal <= count:
            return (index, *nested_path(child, ordinal))
        ordinal -= count
    return None


def leaf_count(sizes):
    return sizes if isinstance(sizes, int) else sum(leaf_count(child) for child in sizes or ())


def nested_sizes(arg, depth):
    if depth == 1:
        return exp.ArraySize(this=arg.copy())
    element = exp.to_identifier(f"_dp_child_{depth}", quoted=True)
    return exp.Transform(
        this=arg.copy(),
        expression=exp.Lambda(this=nested_sizes(element, depth - 1), expressions=[element.copy()]),
    )


def element_refs(tracer, data, field, row, position):
    """Replace each expanded leaf by the expression supplying this occurrence."""
    details = []

    def evaluate(expression):
        stored = expression.transform(
            lambda node: (
                exp.column(data.stored(node.name), quoted=True) if isinstance(node, exp.Column) else node
            )
        )
        return tracer.cursor.execute(
            f"SELECT {sql(stored)} FROM {qi(data.relation)} WHERE rowid = ?", [row]
        ).fetchone()[0]

    def length(arg):
        if isinstance(arg, exp.Array):
            return len(arg.expressions)
        return evaluate(exp.ArraySize(this=arg.copy())) or 0

    def element(arg, index):
        for part in list_parts(arg):
            size = length(part)
            if index <= size:
                return element(part, index)
            index -= size
        if isinstance(arg, exp.Array):
            return arg.expressions[index - 1]
        return arg

    def selected(node):
        if not isinstance(node, exp.Explode):
            return node
        arg = node.this
        if node.expressions:
            depth = list_depth(evaluate(exp.Typeof(this=arg.copy())))
            path = nested_path(evaluate(nested_sizes(arg, depth)), position)
        else:
            path = (position,) if position <= length(arg) else None
        if path is None:
            details.append(f"NULL padding at position {position}")
            return exp.Null()
        details.append("List element " + "".join(f"[{i}]" for i in path))
        for index in path:
            arg = element(arg, index)
        return arg.copy()

    value = field.transform(selected)
    while choice := value.find(*CONDITIONALS):
        arms, default = branches(choice)
        index = evaluate(branch_index(arms))
        selected_arm = (arms[index][1] if index < len(arms) else default).copy()
        if choice is value:
            value = selected_arm
        else:
            choice.replace(selected_arm)
    return [(data.table, c.name) for c in value.find_all(exp.Column)], details
