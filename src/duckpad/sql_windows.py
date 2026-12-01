"""DuckDB window specifications and execution-time navigation witnesses."""

from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from .reshape import identifier_key
from .util import qi, uid

NAVIGATION = (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue)
RANKING = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.PercentRank, exp.CumeDist, exp.Ntile)


def qualify_query(tree, schema):
    # Inline definitions first so a window key can refer to an earlier SELECT alias.
    expand_windows(tree)
    return qualify(bind_qualify_inputs(tree, schema), dialect="duckdb", schema=schema)


def bind_qualify_inputs(tree, schema):
    """DuckDB resolves QUALIFY names against inputs before SELECT aliases."""
    if not tree.find(exp.Qualify):
        return tree
    for scope in traverse_scope(tree):
        select = scope.expression
        predicate = select.args.get("qualify")
        if not predicate:
            continue
        aliases = {identifier_key(e.alias) for e in select.expressions if e.alias}
        owners, unknown = {}, False
        for alias, (_, source) in scope.selected_sources.items():
            if isinstance(source, exp.Table):
                names = schema.get(source.name)
            elif isinstance(source.expression, exp.Selectable):
                names = source.expression.named_selects
            else:
                names = None
            if names is None or "*" in names:
                unknown = True
                continue
            for name in names:
                owners.setdefault(identifier_key(name), []).append(alias)
        for column in predicate.find_all(exp.Column):
            if column.table or column.find_ancestor(exp.Select) is not select:
                continue
            key = identifier_key(column.name)
            if key not in aliases:
                continue
            candidates = owners.get(key, [])
            if len(candidates) == 1 and not unknown:
                column.set("table", exp.to_identifier(candidates[0], quoted=True))
            elif candidates or unknown:
                # USING/NATURAL keys, ambiguous names or unexpanded stars: binding the
                # SELECT alias instead would change the rows the query keeps.
                raise ValueError("A QUALIFY name shadowed by a SELECT alias could not be resolved.")
    return tree


def expand_windows(tree):
    """Inline named specifications within their SELECT scope, including inherited clauses."""
    for select in tree.find_all(exp.Select):
        definitions = {identifier_key(w.name): w for w in select.args.get("windows") or []}
        if not definitions:
            continue
        select.set("windows", None)
        for window in select.find_all(exp.Window):
            if window.find_ancestor(exp.Select) is not select:
                continue
            alias = window.alias
            seen = set()
            while alias:
                name = identifier_key(alias)
                if name in seen or name not in definitions:
                    raise ValueError("The named window specification could not be resolved.")
                seen.add(name)
                definition = definitions[name]
                for key in ("partition_by", "order", "spec"):
                    clause = definition.args.get(key)
                    if clause and not window.args.get(key):
                        window.set(
                            key, [e.copy() for e in clause] if isinstance(clause, list) else clause.copy()
                        )
                alias = definition.alias
            window.set("alias", None)
    return tree


def navigation(window):
    function = window.this
    if isinstance(function, (exp.IgnoreNulls, exp.RespectNulls)):
        function = function.this
    return function if isinstance(function, NAVIGATION) else None


def simple_navigation(function):
    return not isinstance(function.this, exp.Order) and all(
        not arg or not arg.find(exp.Column, exp.Query)
        for arg in (function.args.get("offset"), function.args.get("default"))
    )


def ordered_navigation(cursor, window, sources, proofs):
    """Prove unique integer partition/order tuples with one streaming scan.

    A strictly increasing scan proves uniqueness regardless of the scan order.
    Restrict this optimization to partitioned windows over one retained table so
    a lookup can replay just the selected partition. Other shapes keep the pair.
    """
    if len(sources) != 1 or not window.args.get("partition_by") or not window.args.get("order"):
        return False
    source = next(iter(sources.values()))
    keys = [*window.args["partition_by"], *(e.this for e in window.args["order"].expressions)]
    types = {source.stored(c["name"]): c["type"] for c in source.columns}
    integers = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"}
    if not all(isinstance(key, exp.Column) and types.get(key.name) in integers for key in keys):
        return False
    names = tuple(qi(key.name) for key in keys)
    if names not in proofs:
        current = ", ".join(f"{n} AS k{i}" for i, n in enumerate(names))
        previous = ", ".join(f"lag({n}) OVER () AS p{i}" for i, n in enumerate(names))
        left = ", ".join(f"k{i}" for i in range(len(names)))
        right = ", ".join(f"p{i}" for i in range(len(names)))
        nulls = " OR ".join(f"k{i} IS NULL" for i in range(len(names)))
        proofs[names] = not cursor.execute(
            f"SELECT 1 FROM (SELECT {current}, {previous} FROM {qi(source.relation)}) pairs "
            f"WHERE {nulls} OR (p0 IS NOT NULL AND ({left}) <= ({right})) LIMIT 1"
        ).fetchone()
    return proofs[names]


def capture_navigation(cursor, select, sources, witnesses, kinds):
    """Select a single struct so even a tied or NULL value keeps its actual input occurrence.

    `kinds` gives the type of the identities stored for each alias, as its witness stores them.
    """
    extra = []
    proofs = {}
    replacements = {}
    for index, projection in enumerate(select.expressions):
        window = projection.this if isinstance(projection, exp.Alias) else projection
        if (
            not isinstance(window, exp.Window)
            or not (function := navigation(window))
            or not simple_navigation(function)
        ):
            continue
        aliases = list(dict.fromkeys(c.table for c in function.this.find_all(exp.Column)))
        if not aliases or any(alias not in witnesses for alias in aliases):
            continue
        if ordered_navigation(cursor, window, sources, proofs):
            for alias in aliases:
                witnesses[alias].setdefault("ordered_navigation", []).append(str(index))
            continue
        packed = window.copy()
        nav = navigation(packed)
        argument = nav.this
        fields = {"cell": argument}
        for i, alias in enumerate(aliases):
            rowid = exp.column("rowid", table=alias)
            fields[f"r{i}"] = rowid if kinds[alias] == "BIGINT" else exp.cast(rowid, kinds[alias])
        value = exp.Struct(
            expressions=[exp.PropertyEQ(this=exp.to_identifier(k), expression=v) for k, v in fields.items()]
        )
        if isinstance(window.this, exp.IgnoreNulls):
            value = exp.If(this=argument.copy().is_(exp.Null()), true=exp.Null(), false=value)
        nav.set("this", value)
        if default := nav.args.get("default"):
            fallback = exp.func("cast_to_type", default.copy(), argument.copy())
            nav.set(
                "default",
                exp.Struct(
                    expressions=[
                        exp.PropertyEQ(
                            this=exp.to_identifier(k), expression=fallback if k == "cell" else exp.Null()
                        )
                        for k in fields
                    ]
                ),
            )

        replacements[window] = struct_field(packed, "cell")
        for i, alias in enumerate(aliases):
            hidden = uid("__dp_navigation_")
            witnesses[alias].setdefault("navigation", {})[str(index)] = hidden
            extra.append(struct_field(packed, f"r{i}").as_(hidden, quoted=True))
    if replacements:
        # QUALIFY and ORDER BY can contain copies of a projected window after qualification.
        select = select.transform(lambda node: replacements[node].copy() if node in replacements else node)
        for expression in extra:
            select.append("expressions", expression)
    return select


def struct_field(expression, name):
    return exp.Dot(this=exp.Paren(this=expression.copy()), expression=exp.to_identifier(name))
