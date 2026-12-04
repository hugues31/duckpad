"""Resolve field and row expansions against a SELECT's public input schema."""

from dataclasses import dataclass
from functools import lru_cache

import sqlglot
from sqlglot import exp

from .element_positions import identifiable_list
from .expansion_sql import expand_selectors, generator, generator_fields, public_order
from .reshape import identifier_key, only, plain_table
from .reshape_columns import UnsupportedReshape, unalias
from .sql_groups import parse_query
from .sql_windows import qualify_query
from .sqlast import is_volatile, sql, volatile_call


def expanding(tree):
    if not isinstance(tree, exp.Select) or tree.args.get("with_"):
        return False
    source = tree.args.get("from_")
    relations = [item.this for item in [source, *tree.args.get("joins", [])] if item]
    aliases = {identifier_key(r.alias_or_name) for r in relations}
    return any(generator(rel) for rel in relations) or any(
        any(node.find_ancestor(exp.Select) is tree for node in p.find_all(exp.Explode, exp.Columns))
        or (isinstance(p, exp.Column) and p.is_star and identifier_key(p.table) not in aliases)
        for p in tree.expressions
    )


@dataclass
class Projection:
    table: str | None
    fields: list
    selection: list

    def definitions(self):
        def refs(expression):
            return list(dict.fromkeys((self.table, c.name) for c in expression.find_all(exp.Column)))

        selection = [
            {"kind": kind, "expression": sql(expression), "refs": refs(expression)}
            for kind, expression in self.selection
        ]
        return [
            {
                "name": item.alias_or_name,
                "expression": sql(unalias(item)),
                "passthrough": isinstance(unalias(item), exp.Column),
                "refs": refs(unalias(item)),
                "selection": selection,
            }
            for item in self.fields
        ]


def bind_generator(query, function, source, inputs):
    if function is None:
        return None, None
    kind = generator(function)
    aliases = function.alias_column_names
    if not kind or len(aliases) > 1:
        raise UnsupportedReshape("This table function has no exact generated-column mapping.")
    generated = function.alias or kind
    function_call = function.copy()
    function_call.set("alias", None)
    formula = function_call.this if isinstance(function_call, exp.Table) else function_call
    if isinstance(formula, exp.Unnest) and len(formula.expressions) != 1:
        raise UnsupportedReshape("This UNNEST needs a single input list.")
    if isinstance(formula, exp.Unnest):
        arg = formula.expressions[0]
        if not identifiable_list(arg):
            raise UnsupportedReshape(
                "This UNNEST needs an element position to identify the contributing input cell."
            )
        formula = exp.Explode(this=arg.copy())
    if source and generated.casefold() == source.alias_or_name.casefold():
        raise UnsupportedReshape("Give the table function a distinct alias.")
    # Give the qualifier the public columns bound at this table function.
    virtual = "_dp_function"
    while virtual in inputs:
        virtual += "_"
    inputs[virtual] = dict.fromkeys(generator_fields(function), "UNKNOWN")
    fake = exp.alias_(exp.to_table(virtual), generated, table=True, quoted=True)
    (query.args["joins"][0] if query.args.get("joins") else query.args["from_"]).set("this", fake)

    return generated, formula


def public_projection(tree, source, columns):
    query = tree.copy()
    query.set("expressions", expand_selectors(query.expressions, columns, bool(query.args.get("joins"))))
    if source and identifier_key(source.alias_or_name) not in {identifier_key(n) for n in columns}:
        for col in list(query.find_all(exp.Column)):
            if not col.table and identifier_key(col.name) == identifier_key(source.alias_or_name):
                col.replace(
                    exp.Struct(
                        expressions=[
                            exp.PropertyEQ(
                                this=exp.to_identifier(n, quoted=True),
                                expression=exp.column(n, table=source.alias_or_name, quoted=True),
                            )
                            for n in columns
                        ]
                    )
                )
    return query


def capture_projection(tree, columns, hidden):
    """Keep the original SQL bindings and exclude the private witness from public stars."""
    source = tree.args["from_"].this
    query = public_projection(tree, source, columns)
    for item in query.expressions:
        if isinstance(item, exp.Star):
            star = item
        elif (
            isinstance(item, exp.Column)
            and item.is_star
            and identifier_key(item.table) == identifier_key(source.alias_or_name)
        ):
            star = item.this
        else:
            continue
        star.append("except_", exp.column(hidden, quoted=True))
    return query


def expand_structs(items, columns):
    names = {identifier_key(n): n for n in columns}
    public = []
    for item in items:
        value = unalias(item)
        struct_star = isinstance(value, exp.Dot) and value.expression.is_star
        if struct_star or isinstance(value, exp.Explode):
            arg = value.this
            if isinstance(arg, exp.Column) and identifier_key(arg.name) in names:
                dtype = exp.DataType.build(columns[names[identifier_key(arg.name)]], dialect="duckdb")
                if dtype.is_type(exp.DataType.Type.STRUCT):
                    if value.expressions:
                        raise UnsupportedReshape("Recursive struct fields need a nested field mapping.")
                    if struct_star and any(value.expression.args.values()):
                        raise UnsupportedReshape("This struct star has unsupported field modifiers.")
                    for child in dtype.expressions:
                        extract = exp.StructExtract(
                            this=arg.copy(), expression=exp.Literal.string(child.name)
                        )
                        public.append(extract.as_(child.name, quoted=True))
                    continue
            if struct_star:
                raise UnsupportedReshape("The fields of this struct expansion could not be resolved.")
        public.append(item)
    return public


def resolve_projection(tree, schema, output_names=None):
    """Keep the native FROM for capture and resolve generated fields to their formulas for tracing."""
    if (
        not only(tree, "expressions", "from_", "joins", "where", "order", "limit", "offset")
        or tree.find(exp.Subquery, exp.Window, exp.AggFunc)
        or (is_volatile(tree) and not generated_draws(tree))
    ):
        raise UnsupportedReshape("This expansion needs a separate projection step to trace its occurrences.")
    for clause in (tree.args.get("where"), tree.args.get("order")):
        if clause and clause.find(exp.Star, exp.Columns):
            raise UnsupportedReshape("Name the expansion's filter and ordering columns explicitly.")
    relation = tree.args["from_"].this if tree.args.get("from_") else None
    source = relation if relation and plain_table(relation) else None
    function = None if source else relation
    joins = tree.args.get("joins") or []
    if joins:
        if (
            len(joins) != 1
            or not source
            or not only(joins[0], "this", "kind", "on")
            or (joins[0].args.get("on") and joins[0].args["on"] != exp.true())
            or joins[0].kind not in ("", "CROSS")
        ):
            raise UnsupportedReshape("Trace a single CROSS JOIN expansion in its own step.")
        function = joins[0].this
    if source and source.name not in schema:
        raise UnsupportedReshape("The expansion needs the materialized input schema.")
    columns = schema[source.name] if source else {}
    names = {identifier_key(n): n for n in columns}
    query = public_projection(tree, source, columns)
    inputs = {source.name: columns} if source else {}
    generated, formula = bind_generator(query, function, source, inputs)
    try:
        query = qualify_query(query, inputs)
        if formula is not None:
            probe = exp.select(formula.copy())
            if source:
                probe = probe.from_(source.copy())
            formula = unalias(qualify_query(probe, {source.name: columns} if source else {}).expressions[0])
    except (sqlglot.errors.SqlglotError, ValueError) as error:
        raise UnsupportedReshape("The input columns of this expansion could not be resolved.") from error

    public = expand_structs(query.expressions, columns)
    public_order(query, len(public))
    if output_names is not None and len(public) != len(output_names):
        raise UnsupportedReshape("The expansion does not match the stored output columns.")

    def resolve(node):
        if isinstance(node, exp.Column):
            if formula is not None and generated and identifier_key(node.table) == identifier_key(generated):
                if (
                    function
                    and node.name == generator_fields(function)[-1]
                    and len(generator_fields(function)) == 2
                ):
                    return exp.Anonymous(this="ordinality")
                return formula.transform(resolve_input)
            return resolve_input(node)
        return node

    def resolve_input(node):
        if isinstance(node, exp.Column):
            name = names.get(identifier_key(node.name))
            if not name or not source or identifier_key(node.table) != identifier_key(source.alias_or_name):
                raise UnsupportedReshape("This expansion has an unresolved input column.")
            return exp.column(name, quoted=True)
        return node

    fields = [
        unalias(item)
        .transform(resolve)
        .as_(output_names[i] if output_names else item.alias_or_name, quoted=True)
        for i, item in enumerate(public)
    ]
    selection = []
    if formula is not None:
        selection.append(("expansion", formula.transform(resolve_input)))
    explodes = [e for item in public for e in item.find_all(exp.Explode)]
    if explodes and function:
        raise UnsupportedReshape("Nested table and SELECT expansions need separate element positions.")
    for explode in explodes:
        if not identifiable_list(explode.this):
            raise UnsupportedReshape("The element layout of this computed list is unresolved.")
        selection.append(("expansion", explode.transform(resolve)))
    for key in ("where", "order"):
        clause = query.args.get(key)
        if clause is None:
            continue

        def clause_column(node):
            if isinstance(node, exp.Column) and not node.table:
                for item, field_item in zip(public, fields, strict=True):
                    if identifier_key(item.alias_or_name) == identifier_key(node.name):
                        return unalias(field_item).copy()
            return resolve(node)

        resolved = clause.transform(clause_column)
        if key == "order":
            for term in resolved.expressions:
                if isinstance(term.this, exp.Literal) and term.this.is_int:
                    position = int(term.this.this)
                    if 1 <= position <= len(fields):
                        term.set("this", unalias(fields[position - 1]).copy())
        selection.append((key, resolved))
    return Projection(source.name if source else None, fields, selection)


def dataset_projection(tree, datasets, output):
    schema = {
        table.name: {c["name"]: c["type"] for c in datasets[table.name].columns}
        for table in tree.find_all(exp.Table)
        if table.name in datasets
    }
    return resolve_projection(tree, schema, [c["name"] for c in output])


def standalone_volatile(tree):
    return (
        isinstance(tree, exp.Select)
        and not tree.args.get("from_")
        and is_volatile(tree)
        and all(s is tree for s in tree.find_all(exp.Query))
    )


@lru_cache(maxsize=256)
def standalone_volatile_query(query):
    try:
        return standalone_volatile(parse_query(query))
    except sqlglot.errors.SqlglotError:
        return False


def generated_draws(tree):
    """Bare calls over a standalone generator already live in the public output."""
    return (
        generated_source(tree)
        and expanding(tree)
        and all(not is_volatile(field) or volatile_call(unalias(field)) for field in tree.expressions)
        and all(not is_volatile(c) for c in tree.iter_expressions() if c.arg_key != "expressions")
    )


def generated_source(tree):
    """A SELECT over a standalone generator, without nested reads, has no materialized input cell."""
    source = tree.args.get("from_")
    if standalone_volatile(tree):
        return True
    return (
        expanding(tree)
        and not tree.args.get("joins")
        and (not source or generator(source.this))
        and all(select is tree for select in tree.find_all(exp.Select))
    )


@lru_cache(maxsize=256)
def generated_query(query):
    try:
        return bool(query) and generated_source(parse_query(query))
    except sqlglot.errors.SqlglotError:
        return False


def lineage_source(data):
    return data.source and not generated_query(data.query)
