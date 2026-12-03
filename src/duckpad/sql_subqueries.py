"""Bind nested SELECTs to execution stages with explicit occurrence identities."""

from sqlglot import exp

from .reshape import identifier_key, only, plain_table
from .sql_windows import qualify_query
from .sqlast import has_expanding_macro, is_volatile, sql
from .util import qi, uid


class Unsupported(Exception):
    """Splitting this query has no proven native-equivalent occurrence mapping."""


def recursive_member(cte, *, column_dependencies=False):
    """A linear recursive term with one reference to the preceding iteration."""
    union = cte.this
    name = identifier_key(cte.alias)
    if (
        not isinstance(union, exp.Union)
        or (
            not column_dependencies
            and (union.args.get("distinct") is not False or cte.args.get("key_expressions"))
        )
        or not only(union, "this", "expression", "distinct")
        or not only(cte, "this", "alias", "materialized", "key_expressions")
    ):
        raise Unsupported
    seed, term = union.this, union.expression
    refs = [t for t in term.find_all(exp.Table) if identifier_key(t.name) == name]
    if (
        not isinstance(seed, exp.Select)
        or any(identifier_key(t.name) == name for t in seed.find_all(exp.Table))
        or not isinstance(term, exp.Select)
        or not only(term, "expressions", "from_", "joins", "where")
        or term.find(exp.Subquery, exp.AggFunc, exp.Window, exp.Explode)
        or len(refs) != 1
        or not plain_table(refs[0])
        or any(t.db or t.catalog for t in term.find_all(exp.Table))
    ):
        raise Unsupported
    return seed, term, name


def repeats_seed(cte):
    """UNION of the seed with its unchanged tuple reaches a fixed point immediately."""
    if cte.args.get("key_expressions") or not cte.this.args.get("distinct"):
        return False
    seed, term, reference = recursive_member(cte, column_dependencies=True)
    names = cte.alias_column_names or seed.named_selects
    if not only(term, "expressions", "from_") or not term.args.get("from_"):
        return False
    source = term.args["from_"].this
    if not plain_table(source) or identifier_key(source.name) != reference:
        return False
    if term.expressions == [exp.Star()]:
        return True
    return len(names) == len(term.expressions) and all(
        isinstance(e.unalias(), exp.Column)
        and identifier_key(e.unalias().name) == identifier_key(name)
        and (
            not e.unalias().table or identifier_key(e.unalias().table) == identifier_key(source.alias_or_name)
        )
        for e, name in zip(term.expressions, names, strict=True)
    )


def constant_recursion(tree):
    """A linear recursion whose seed and transitions have no external input cells."""
    with_ = tree.args.get("with_")
    if not with_ or not with_.args.get("recursive") or len(with_.expressions) != 1:
        return False
    (cte,) = with_.expressions
    if not (cte.args.get("key_expressions") or cte.this.args.get("distinct")):
        return False
    try:
        _, _, name = recursive_member(cte, column_dependencies=True)
    except Unsupported:
        return False
    return all(plain_table(t) and identifier_key(t.name) == name for t in tree.find_all(exp.Table))


def inline_lateral(tree, schema):
    """Inline a lateral scalar projection evaluated once per outer occurrence."""
    joins = tree.args.get("joins") or []
    if len(joins) != 1 or joins[0].kind != "CROSS" or not isinstance(joins[0].this, exp.Lateral):
        raise Unsupported
    tree = qualify_query(tree.copy(), schema)
    join = tree.args["joins"][0]
    lateral = join.this
    if not isinstance(lateral.this, exp.Subquery) or lateral.alias_column_names:
        raise Unsupported
    inner = lateral.this.this
    if not isinstance(inner, exp.Select) or not only(inner, "expressions"):
        raise Unsupported
    if (
        len(list(tree.find_all(exp.Select))) != 2
        or is_volatile(inner)
        or has_expanding_macro(inner)
        or any(
            field.find(exp.Query, exp.AggFunc, exp.Window, exp.Explode, exp.Unnest, exp.Anonymous)
            for field in inner.expressions
        )
    ):
        raise Unsupported
    fields = {e.alias_or_name: e.unalias() for e in inner.expressions}
    if len(fields) != len(inner.expressions) or not all(fields):
        raise Unsupported
    tree.set("joins", None)
    return tree.transform(
        lambda c: (
            exp.Paren(this=fields[c.name].copy())
            if isinstance(c, exp.Column) and c.table == lateral.alias_or_name
            else c
        )
    )


def capture_subqueries(query, tables, store, cursor):
    """Decorrelate equality lookups and positive membership filters over one input.

    Every inner stage has at most one row per lookup key. Its grouping keys or
    row witnesses retain all matching input occurrences for subsequent navigation.
    """
    schema = {name: {c["name"]: c["type"] for c in data.columns} for name, data in tables.items()}
    source = query.args.get("from_")
    if not source or not plain_table(source.this) or query.args.get("joins"):
        raise Unsupported
    # Qualification resolves stars and distinguishes inner names from outer references.
    tree = qualify_query(query.copy(), schema)
    inner_queries = [q for q in tree.find_all(exp.Select) if q is not tree]
    if not inner_queries or any(inner.find_ancestor(exp.Select) is not tree for inner in inner_queries):
        raise Unsupported
    for inner in inner_queries:
        capture_lookup(tree, inner, schema, store, cursor)
    return tree


def capture_lookup(tree, inner, schema, store, cursor):
    source = tree.args["from_"].this
    outer = source.alias_or_name
    outer_fields = {identifier_key(k): v for k, v in schema[source.name].items()}
    if not only(inner, "expressions", "from_", "where", "order", "limit") or not inner.args.get("from_"):
        raise Unsupported
    relation = inner.args["from_"].this
    if not plain_table(relation) or relation.name not in schema:
        raise Unsupported
    alias = relation.alias_or_name
    # The same alias in an uncorrelated subquery belongs to its inner scope.
    fields = {identifier_key(k): v for k, v in schema[relation.name].items()}
    container = inner.parent
    exists = isinstance(container, exp.Exists)
    membership = isinstance(container.parent, exp.In) and container.arg_key == "query"
    predicate = container.parent if membership else container
    if membership and len(inner.expressions) != 1:
        raise Unsupported
    if exists or membership:
        # Positive conjuncts filter UNKNOWN just like FALSE. Outside this
        # position a join would lose SQL's three-valued boolean semantics.
        ancestor = predicate.parent
        while isinstance(ancestor, (exp.And, exp.Paren)):
            ancestor = ancestor.parent
        if ancestor is not tree.args.get("where") or inner.find(exp.AggFunc, exp.Window, exp.Explode):
            raise Unsupported
    elif (
        not isinstance(container, exp.Subquery)
        or isinstance(container.parent, (exp.Any, exp.All))
        or len(inner.expressions) != 1
    ):
        raise Unsupported
    selected = inner.expressions[0].unalias()
    keys, comparisons, local = [], [], []
    lookup = uid("lookup_")

    def key_pair(left, right):
        # Grouping before an implicit cast or a collation can split keys
        # DuckDB compares as equal. Only group on identical numeric types.
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            raise Unsupported
        typ = fields.get(identifier_key(right.name), "")
        if (
            left.table != outer
            or right.table != alias
            or typ != outer_fields.get(identifier_key(left.name))
            or typ
            not in {
                "TINYINT",
                "SMALLINT",
                "INTEGER",
                "BIGINT",
                "HUGEINT",
                "UTINYINT",
                "USMALLINT",
                "UINTEGER",
                "UBIGINT",
                "UHUGEINT",
                "DATE",
                "BOOLEAN",
            }
        ):
            raise Unsupported
        name = f"key_{len(keys) + 1}"
        keys.append(right.copy().as_(name))
        comparisons.append(left.copy().eq(exp.column(name, table=lookup)))

    if clause := inner.args.get("where"):
        for part in clause.this.flatten() if isinstance(clause.this, exp.And) else [clause.this]:
            if all(c.table == alias for c in part.find_all(exp.Column)):
                local.append(part.copy())
            elif isinstance(part, exp.EQ):
                left, right = part.this, part.expression
                if isinstance(left, exp.Column) and left.table == alias:
                    left, right = right, left
                key_pair(left, right)
            else:
                raise Unsupported
    if any(c.table != alias for c in selected.find_all(exp.Column)):
        raise Unsupported
    if membership:
        key_pair(predicate.this, selected)
    value = exp.Count(this=exp.Star()) if exists or membership else selected.copy()
    aggregate = isinstance(value, exp.AggFunc)
    if value.find(exp.Window, exp.Explode) or (value.find(exp.AggFunc) and not aggregate):
        raise Unsupported
    stage = exp.select(*keys, value.as_("value")).from_(relation.copy())
    if local:
        stage = stage.where(*local)
    if keys and aggregate:
        stage = stage.group_by(*(k.this.copy() for k in keys))
    if inner.args.get("order") or inner.args.get("limit"):
        # Materialize the native uncorrelated single-row page once. The stage
        # carries the occurrence from the same execution that supplied the value.
        limit = inner.args.get("limit")
        if (
            keys
            or aggregate
            or exists
            or membership
            or not limit
            or limit.expression != exp.Literal.number(1)
        ):
            raise Unsupported
        order = inner.args.get("order")
        if order:
            order = order.copy()
            for column in list(order.find_all(exp.Column)):
                if not column.table and column.name == inner.expressions[0].alias:
                    column.replace(selected.copy())
            if any(c.table != alias for c in order.find_all(exp.Column)):
                raise Unsupported
        stage.set("order", order.copy() if order else None)
        stage.set("limit", limit.copy())
    data = store(stage, "membership" if exists or membership else "scalar subquery")
    if not aggregate:
        if keys:
            grouped = ", ".join(qi(k.alias) for k in keys)
            if cursor.execute(
                f"SELECT 1 FROM {qi(data.table)} GROUP BY {grouped} HAVING count(*) > 1 LIMIT 1"
            ).fetchone():
                raise Unsupported
        elif data.count > 1:
            raise Unsupported
    joined = exp.alias_(exp.to_table(data.table), lookup, table=True)
    result = exp.column("value", table=lookup)
    tree.join(
        joined,
        on=exp.and_(*comparisons) if comparisons else exp.true(),
        join_type="inner" if exists or membership else "left",
        copy=False,
    )
    if exists or membership:
        predicate.replace(result > 0)
    else:
        if keys and aggregate:
            # An unmatched key reads the aggregate of an empty input. Only count-like
            # aggregates return 0 there, and they never return NULL for a group.
            empty = exp.select(value.copy()).from_(relation.copy()).where(exp.false())
            (empty,) = cursor.execute(sql(empty)).fetchone()
            if empty is not None:
                if type(empty) is not int or empty != 0:
                    raise Unsupported
                result = exp.Coalesce(this=result, expressions=[exp.Literal.number(0)])
        if tree.args.get("group"):
            # The scalar is constant per outer group only for an uncorrelated lookup.
            if keys or not only(tree.args["group"], "expressions"):
                raise Unsupported
            tree.args["group"].append("expressions", result.copy())
        container.replace(result)


def static_recursion(tree):
    """Expand a linear recursive column dependency graph to its transitive closure.

    With N output columns every reachable column is within N edges of a seed
    or a term input. UNION keeps both previous and newly reachable origins.
    No data is needed, including for queries whose depth depends on the rows.
    """
    for with_ in tree.find_all(exp.With):
        if not with_.args.get("recursive"):
            continue
        definitions = []
        for cte in with_.expressions:
            name = identifier_key(cte.alias)
            if not any(identifier_key(t.name) == name for t in cte.this.find_all(exp.Table)):
                definitions.append(cte)
                continue
            seed, term, reference = recursive_member(cte, column_dependencies=True)
            names = cte.alias_column_names or seed.named_selects
            if not names or "*" in names or len(names) != len(seed.expressions) or len(names) > 32:
                raise Unsupported
            previous = uid("rec_seed_")
            alias = cte.args["alias"].copy()
            alias.set("this", exp.to_identifier(previous))
            seed = seed.copy()
            seed.meta["recursive_origin"] = cte.alias
            definitions.append(exp.CTE(this=seed, alias=alias))
            for i in range(len(names) + 1):
                step = term.copy()
                source = next(t for t in step.find_all(exp.Table) if identifier_key(t.name) == reference)
                source.replace(
                    exp.alias_(exp.to_table(previous), source.alias_or_name, table=True, quoted=True)
                )
                body = exp.select("*").from_(exp.to_table(previous)).union(step, distinct=False)
                alias = cte.args["alias"].copy()
                if i < len(names):
                    previous = uid("rec_step_")
                    alias.set("this", exp.to_identifier(previous))
                if i == len(names):
                    keys = cte.args.get("key_expressions")
                    if keys and all(isinstance(k, exp.Identifier) for k in keys):
                        body.meta["recursive_keys"] = ("USING KEY", [k.name for k in keys])
                    elif cte.this.args.get("distinct"):
                        body.meta["recursive_keys"] = ("UNION DISTINCT", names)
                body.meta["recursive_origin"] = cte.alias
                definitions.append(exp.CTE(this=body, alias=alias))
        with_.set("recursive", False)
        with_.set("expressions", definitions)
