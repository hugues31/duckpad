"""Static SQL column dependencies. Never execute SQL or inspect row values."""

from contextlib import suppress

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope

from .column_reshape import MissingPivotSchema, project_reshape
from .expansion_sql import has_selectors, scalar_columns, split_expansion
from .projection import expanding, resolve_projection
from .reshape import identifier_key, set_inputs
from .reshape_columns import UnsupportedReshape
from .sql_groups import parse_query, selection_key
from .sql_operations import set_operation
from .sql_subqueries import Unsupported, inline_lateral, static_recursion
from .sql_windows import NAVIGATION, qualify_query
from .sqlast import expand_group_by_all, sql, volatile_call


class Incomplete(ValueError):
    """A construct whose column semantics we cannot prove."""


def unique(items):
    return list(dict.fromkeys(items))


def keyed(items, name=str):
    """Items by identifier key. The first one wins, as a scan in order would find it."""
    found = {}
    for item in items:
        found.setdefault(identifier_key(name(item)), item)
    return found


def analyze(query, schema, labels=None, bindings=None, *, output_names=None, pivot_schema=None):
    """Return each projection's value inputs separately from its row-selection inputs.

    Qualification expands stars (including EXCLUDE/REPLACE), join aliases and CTE aliases.
    References are resolved through scopes, never by matching unqualified column names.
    """
    tree = parse_query(query)
    # DuckDB names a bare random/clock/UUID column after the call. Qualify
    # would otherwise assign _col_N and lose its match to the public schema.
    for field in list(tree.expressions):
        if volatile_call(field):
            field.replace(field.as_(sql(field), quoted=True))
    if has_selectors(tree) and (source := tree.args.get("from_")) and source.this.name in schema:
        try:
            tree = scalar_columns(tree, schema[source.this.name], output_names)
        except UnsupportedReshape as error:
            raise Incomplete(str(error)) from error
    if expanding(tree) and (split := split_expansion(tree, schema)):
        inner, original, outer, names = split
        stage = "_dp_expansion"
        while stage in schema:
            stage += "_"
        outputs = analyze(sql(inner), schema, output_names=names)
        mapping = {o["name"]: o for o in outputs}
        outer.args["from_"].set(
            "this", exp.alias_(exp.to_table(stage), original.alias_or_name, table=True, quoted=True)
        )
        result = analyze(
            sql(outer),
            {**schema, stage: dict.fromkeys(names, "UNKNOWN")},
            labels,
            bindings,
            output_names=output_names,
        )

        def resolve(refs):
            return unique(r for t, n in refs for r in (mapping[n]["refs"] if t == stage else [(t, n)]))

        for field in result:
            # A direct reference to the expansion stage still computes a value if that
            # stage extracted a field or generated an element.
            field["passthrough"] &= all(mapping[n]["passthrough"] for t, n in field["refs"] if t == stage)
            field["refs"] = resolve(field["refs"])
            field["selection"] = [{**c, "refs": resolve(c["refs"])} for c in field["selection"]] + outputs[0][
                "selection"
            ]
        return result
    if expanding(tree):
        try:
            return resolve_projection(tree, schema, output_names).definitions()
        except UnsupportedReshape as error:
            raise Incomplete(str(error)) from error
    if tree.find(exp.Pivot):
        try:
            tree = project_reshape(tree, schema, analyze, output_names, pivot_schema)
        except MissingPivotSchema as error:
            raise Incomplete("dynamic_pivot_schema") from error
        except UnsupportedReshape as error:
            raise Incomplete(str(error)) from error
    if not isinstance(tree, exp.Query):
        raise Incomplete("query")
    labels = labels or {}
    bindings = bindings or {}
    # A wide query resolves every column by name: each relation is indexed once, not scanned per column.
    columns, selects, named = {}, {}, {}

    def input_column(table, name):
        """The column of an input that a name designates."""
        if table not in columns:
            columns[table] = keyed(schema[table])
        return columns[table].get(identifier_key(name))

    def selected(query, name):
        """The projection of a SELECT that a name designates."""
        if id(query) not in selects:
            # The query stays referenced with its index, so no later object takes its identity.
            selects[id(query)] = query, keyed(query.selects, lambda item: item.alias_or_name)
        return selects[id(query)][1].get(identifier_key(name))

    def names_of(query):
        """The output names of a query, and the position of each."""
        if id(query) not in named:
            names = query.named_selects
            named[id(query)] = query, names, keyed(range(len(names)), names.__getitem__)
        return named[id(query)][1:]

    def shared(name):
        """Whether several inputs of the query have a column of this name."""
        return sum(input_column(table, name) is not None for table in schema) > 1

    def display(expression):
        """SQL as its author would write it: input columns are qualified, by the name of
        their input, only when two inputs share the column name."""

        def readable(item):
            if isinstance(item, exp.Placeholder) and item.name in bindings:
                return exp.convert(bindings[item.name])
            if isinstance(item, exp.Column) and item.table in schema:
                table = exp.to_identifier(labels.get(item.table, item.table)) if shared(item.name) else None
                return exp.column(exp.to_identifier(item.name), table=table)
            if isinstance(item, exp.Identifier) and item.name in labels:
                return exp.to_identifier(labels[item.name])
            return item

        return sql(expression.transform(readable))

    if (
        isinstance(tree, exp.Union)
        and tree.args.get("by_name")
        and (tables := set_inputs(tree, {name: name for name in schema}))
        and not any(tree.args.get(key) for key in ("order", "limit", "offset"))
    ):
        # DuckDB keeps the first spelling and appends right-only columns in order.
        names = {}
        sources = {}
        for table in tables.values():
            for column in schema[table]:
                key = identifier_key(column)
                names.setdefault(key, column)
                sources.setdefault(key, []).append((table, column))
        selection = []
        if tree.args.get("distinct"):
            refs = unique([ref for values in sources.values() for ref in values])
            selection.append({"kind": "union", "expression": "UNION BY NAME", "refs": refs})
        expression = display(tree)
        return [
            {
                "name": name,
                "refs": unique(sources[key]),
                "expression": expression,
                "passthrough": False,
                "selection": selection,
            }
            for key, name in names.items()
        ]

    if tree.find(exp.Lateral):
        # Other LATERAL forms keep their own incomplete reason below.
        with suppress(Unsupported):
            tree = inline_lateral(tree, schema)
    try:
        static_recursion(tree)
    except Unsupported as error:
        raise Incomplete("recursive_reference") from error
    if any(
        isinstance(item, (exp.Pivot, exp.Unnest, exp.Explode, exp.Columns))
        or (isinstance(item, exp.CTE) and item.args.get("recursive"))
        or (isinstance(item, exp.With) and item.args.get("recursive"))
        or (isinstance(item, exp.Anonymous) and item.name.upper() == "COLUMNS")
        for item in tree.walk()
    ):
        raise Incomplete("unsupported_construct")
    try:
        tree = expand_group_by_all(qualify_query(tree, schema))
    except ValueError as error:
        raise Incomplete(str(error)) from error
    root = build_scope(tree)
    if root is None:
        raise Incomplete("scope")
    scopes = {id(scope.expression): scope for scope in root.traverse()}
    for scope in scopes.values():
        for source in scope.sources.values():
            if isinstance(source, exp.Table) and source.name not in schema:
                raise Incomplete("external_relation")
            # `FROM t AS x(a, b)` renames columns by position, which scopes do not track.
            if isinstance(source, exp.Table) and source.args.get("alias") and source.args["alias"].columns:
                raise Incomplete("table_alias_columns")
    memo = {}

    def projection(scope, name):
        key = (id(scope), identifier_key(name))
        if key in memo:
            if memo[key] is None:
                raise Incomplete("recursive_reference")
            return memo[key]
        memo[key] = None
        query = scope.expression
        if isinstance(query, exp.SetOperation):
            left, right = scope.set_operation_scopes
            index = names_of(query)[1].get(identifier_key(name))
            if index is None:
                raise Incomplete("set_alignment")
            refs = []
            for child in (left, right) if isinstance(query, exp.Union) else (left,):
                child_names, positions = names_of(child.expression)
                if query.args.get("by_name"):
                    position = positions.get(identifier_key(name))
                    if position is None:
                        continue
                    found = child_names[position]
                else:
                    found = child_names[index]
                refs.extend(projection(child, found)[0])
            refs = unique(refs)
            result = (refs, query.copy(), False)
        elif (
            isinstance(query, exp.Lateral)
            and isinstance(query.this, exp.Subquery)
            and not query.alias_column_names
        ):
            child = scopes.get(id(query.this.this))
            if child is None:
                raise Incomplete("unsupported_scope")
            result = projection(child, name)
        elif isinstance(query, exp.Values):
            names = {identifier_key(n): n for n in query.alias_column_names}
            if identifier_key(name) not in names:
                raise Incomplete("values_expression")
            # A literal column supplies its own values and has no upstream dataset.
            result = ([], exp.column(names[identifier_key(name)], table=query.alias, quoted=True), False)
        elif isinstance(query, exp.Select):
            field = selected(query, name)
            if field is None or field.is_star:
                raise Incomplete("unknown_column")
            value = field.this if isinstance(field, exp.Alias) else field
            refs, expression = resolve(scope, value, value_expression=True)
            result = (refs, expression, bool(refs) and isinstance(expression, exp.Column))
        else:
            raise Incomplete("unsupported_scope")
        memo[key] = result
        return result

    def resolve(scope, expression, value_expression=False):
        refs = []

        def replace(item, collect):
            if isinstance(item, exp.Exists):
                # Presence depends on the inner row conditions, not its SELECT list.
                return item.copy()
            if isinstance(item, exp.Subquery) or (
                isinstance(item, exp.Select) and isinstance(item.parent, (exp.All, exp.Array))
            ):
                nested = scopes.get(id(item.this if isinstance(item, exp.Subquery) else item))
                if (
                    nested is None
                    or not isinstance(nested.expression, exp.Query)
                    or len(nested.expression.named_selects) != 1
                ):
                    raise Incomplete("subquery")
                found, _, _ = projection(nested, nested.expression.named_selects[0])
                if collect:
                    refs.extend(found)
                # Preserve scalar-subquery semantics in the displayed SQL. Inlining an
                # aggregate here would misleadingly turn it into an outer aggregate.
                return item.copy()
            if not isinstance(item, exp.Column):
                return item
            owner = scope
            source = owner.sources.get(item.table)
            while source is None and owner.can_be_correlated and owner.parent:
                owner = owner.parent
                source = owner.sources.get(item.table)
            if not item.table and isinstance(scope.expression, exp.Select):
                # Qualification leaves ORDER BY output aliases (and ordinals) unqualified.
                alias = selected(scope.expression, item.name)
                if isinstance(alias, exp.Alias):
                    found, value, _ = projection(scope, alias.alias)
                    if collect:
                        refs.extend(found)
                    return value.copy() if isinstance(value, exp.Column) else exp.Paren(this=value.copy())
            if isinstance(source, Scope):
                found, value, _ = projection(source, item.name)
                if collect:
                    refs.extend(found)
                if recursive := source.expression.meta.get("recursive_origin"):
                    return exp.Paren(this=exp.column(item.name, table=recursive, quoted=True))
                return value.copy() if isinstance(value, exp.Column) else exp.Paren(this=value.copy())
            if isinstance(source, exp.Table) and source.name in schema:
                column = input_column(source.name, item.name)
                if column is None:
                    raise Incomplete("unknown_column")
                if collect:
                    refs.append((source.name, column))
                return exp.column(column, table=source.name, quoted=True)
            raise Incomplete("unresolved_column")

        # Transform visits the original nodes so subquery scopes keep their identities.
        def visit(item, collect=True):
            replacement = replace(item, collect)
            if replacement is not item:
                return replacement
            result = item.copy()
            ranking_key = selection_key(item) if value_expression else None
            for key, child in item.args.items():
                # A projection reports its window frame and aggregate filter as conditions.
                # Inside a row-selection clause such as QUALIFY, they decide the rows too.
                value_input = collect and not (
                    value_expression
                    and (
                        (isinstance(item, exp.Window) and key in {"partition_by", "order", "spec"})
                        or (isinstance(item, exp.Filter) and key == "expression")
                        or (isinstance(item, NAVIGATION) and key == "offset")
                        or (
                            isinstance(item, exp.Order)
                            and key == "expressions"
                            and not isinstance(item.parent, exp.WithinGroup)
                        )
                        or isinstance(item, (exp.Grouping, exp.GroupingId))
                    )
                )
                if isinstance(child, exp.Expression):
                    result.set(
                        key,
                        visit(child, value_input and child is not ranking_key),
                    )
                elif isinstance(child, list):
                    result.set(
                        key,
                        [
                            visit(v, value_input and v is not ranking_key)
                            if isinstance(v, exp.Expression)
                            else v
                            for v in child
                        ],
                    )
            return result

        result = visit(expression)
        return unique(refs), result

    conditions = []
    seen = set()

    def selection(scope):
        if id(scope) in seen:
            return
        seen.add(id(scope))
        query = scope.expression
        if isinstance(query, exp.SetOperation):
            for child in scope.set_operation_scopes:
                selection(child)
            if keys := query.meta.get("recursive_keys"):
                operator, names = keys
                refs = unique([ref for name in names for ref in projection(scope, name)[0]])
                conditions.append({"kind": "union", "expression": operator, "refs": refs})
            if not isinstance(query, exp.Union) or query.args.get("distinct"):
                refs = unique(
                    [
                        ref
                        for child in scope.set_operation_scopes
                        for name in child.expression.named_selects
                        for ref in projection(child, name)[0]
                    ]
                )
                operator = set_operation(query)
                conditions.append({"kind": operator, "expression": operator.upper(), "refs": refs})
            if order := query.args.get("order"):
                refs = []
                for item in order.expressions:
                    key = item.this
                    if isinstance(key, exp.Column):
                        refs.extend(projection(scope, key.name)[0])
                    elif isinstance(key, exp.Literal) and key.is_int:
                        refs.extend(projection(scope, query.named_selects[int(key.this) - 1])[0])
                    else:
                        raise Incomplete("set_order")
                conditions.append({"kind": "order", "expression": display(order), "refs": unique(refs)})
            for kind in ("limit", "offset"):
                if clause := query.args.get(kind):
                    if clause.find(exp.Query, exp.Column):
                        raise Incomplete("set_limit")
                    conditions.append({"kind": kind, "expression": display(clause), "refs": []})
        elif isinstance(query, exp.Values):
            if any(
                not isinstance(item, (exp.Literal, exp.Boolean, exp.Null))
                for row in query.expressions
                for item in row.expressions
            ):
                raise Incomplete("values_expression")
            conditions.append({"kind": "values", "expression": display(query), "refs": []})
        elif isinstance(query, exp.Select):
            clauses = [
                (key, query.args.get(key))
                for key in ("where", "group", "having", "qualify", "order", "limit", "offset")
            ]
            clauses.extend(("join", join.args.get("on")) for join in query.args.get("joins", []))
            if query.args.get("distinct"):
                distinct = query.args["distinct"]
                refs = (
                    resolve(scope, distinct.args["on"])[0]
                    if distinct.args.get("on")
                    else unique([ref for name in query.named_selects for ref in projection(scope, name)[0]])
                )
                conditions.append(
                    {"kind": "distinct", "expression": display(query.args["distinct"]), "refs": refs}
                )
            for kind, clause in clauses:
                if clause is not None:
                    # GROUP BY ALL depends on every non-aggregate projection.
                    if kind == "group" and clause.args.get("all"):
                        refs = unique(
                            [
                                ref
                                for s in query.selects
                                if not s.find(exp.AggFunc)
                                for ref in projection(scope, s.alias_or_name)[0]
                            ]
                        )
                        rendered = display(clause)
                    else:
                        refs, value = resolve(scope, clause)
                        rendered = display(value)
                        if kind == "join" and clause.parent.kind in {"SEMI", "ANTI"}:
                            rendered = f"{clause.parent.kind} JOIN ON {rendered}"
                    conditions.append({"kind": kind, "expression": rendered, "refs": refs})
        for _, source in scope.selected_sources.values():
            if isinstance(source, Scope):
                selection(source)
        for child in scope.subquery_scopes:
            selection(child)

    selection(root)
    # A recursive predicate can be reached through several column paths.
    conditions = list({(c["kind"], c["expression"], tuple(c["refs"])): c for c in conditions}.values())

    def window_conditions(value):
        result = []
        clauses = [("aggregate_filter", item.expression) for item in value.find_all(exp.Filter)]
        clauses.extend(
            ("order", key.this if isinstance(key, exp.Order) else key)
            for agg in value.find_all(exp.AggFunc)
            if (key := selection_key(agg)) is not None
        )
        clauses.extend(
            ("order", clause)
            for order in value.find_all(exp.Order)
            if not isinstance(order.parent, (exp.Window, exp.Query))
            for clause in order.expressions
        )
        clauses.extend(
            ("window", clause)
            for window in value.find_all(exp.Window)
            for clause in [
                *window.args.get("partition_by", []),
                window.args.get("order"),
                window.args.get("spec"),
            ]
        )
        clauses.extend(
            ("window", nav.args.get("offset"))
            for nav in value.find_all(*NAVIGATION)
            if nav.args.get("offset") and nav.args["offset"].find(exp.Column)
        )
        for kind, clause in clauses:
            if clause is not None:
                refs = unique([(c.table, c.name) for c in clause.find_all(exp.Column)])
                if any(table not in schema for table, _ in refs):
                    raise Incomplete("window_scope")
                result.append({"kind": kind, "expression": display(clause), "refs": refs})
        return result

    return [
        {
            "name": name,
            "refs": refs,
            "expression": display(value),
            "passthrough": passthrough,
            "selection": conditions + window_conditions(value),
        }
        for name in tree.named_selects
        for refs, value, passthrough in [projection(root, name)]
    ]
