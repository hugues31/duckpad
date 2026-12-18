"""Capture the materialized operands of a composed set query in the same execution as its result."""

import logging

import duckdb
import sqlglot
from sqlglot import exp

from .expansion_sql import generator, split_expansion
from .materialize import (
    direct_reshape,
    drop_relations,
    identity_bounds,
    plan_materialization,
    public_view_sql,
    publish_view,
    set_occurrences,
)
from .recursive_stages import Survivors, binary_text, keeps_keys, recursion_mode
from .reshape import identifier_key, only, plain_table, reshape_input, set_branches, set_inputs, star_select
from .sql_subqueries import Unsupported, capture_subqueries, inline_lateral, recursive_member
from .sql_windows import RANKING
from .sqlast import is_volatile, sql
from .util import Problem, qi, uid
from .volatile import volatile_cte


def view_identity(cursor, query, plan, inputs):
    """The rowid expression and exclusive upper bound of an immutable stage view."""
    if (
        isinstance(query, exp.Union)
        and query.args.get("distinct") is False
        and only(query, "this", "expression", "distinct", "by_name")
    ):
        branches = set_inputs(query, inputs)
        if not branches:
            return None
        offset = 0
        cases = []
        augmented, witnesses = set_occurrences(cursor, query, branches, plan["columns"])
        for side, data in branches.items():
            witness = qi(witnesses[side]["column"])
            # Witnesses can be INTEGER while the offset identities exceed 32 bits.
            cases.append(f"WHEN {witness} IS NOT NULL THEN CAST({witness} AS BIGINT) + {offset}")
            offset += data.count if data.row_span is None else data.row_span
        if offset >= 2**63:
            return None
        plan.update(query=augmented, witnesses=witnesses, append_boundary=None)
        return "CASE " + " ".join(cases) + " END", offset
    if not isinstance(query, exp.Select) or len(plan["witnesses"]) != 1:
        return None
    if query.find(exp.Pivot) or not only(query, "expressions", "from_", "where"):
        return None
    # A view is read again during tracing. Admit only deterministic scalar
    # expressions, excluding user functions, expansions, subqueries and windows.
    scalar = (
        exp.Alias,
        exp.Identifier,
        exp.Column,
        exp.Star,
        exp.Literal,
        exp.Null,
        exp.Boolean,
        exp.Paren,
        exp.Neg,
        exp.Not,
        exp.And,
        exp.Or,
        exp.Is,
        exp.EQ,
        exp.NEQ,
        exp.LT,
        exp.LTE,
        exp.GT,
        exp.GTE,
        exp.Add,
        exp.Sub,
        exp.Mul,
        exp.Mod,
        exp.Collate,
    )
    expressions = [*query.expressions]
    if where := query.args.get("where"):
        expressions.append(where.this)
    if any(not isinstance(node, scalar) for e in expressions for node in e.walk()):
        return None
    (data,) = inputs.values()
    row_id = next(iter(plan["witnesses"].values()))["column"]
    return qi(row_id), data.count if data.row_span is None else data.row_span


def projection_view(plan, name, identity):
    public = plan["columns"]
    mapping = {c["name"]: uid("__dp_user_") for c in public if identifier_key(c["name"]) == "rowid"}
    fields = [f"{qi(c['name'])} AS {qi(mapping.get(c['name'], c['name']))}" for c in public]
    fields.extend(qi(w["column"]) for w in plan["witnesses"].values())
    storage = name + "_projection"
    private = f"CREATE VIEW {qi(storage)} AS SELECT {', '.join(fields)}, {identity} AS rowid FROM ({plan['query']}) projected"
    return storage, mapping, private, public_view_sql(name, storage, public, mapping)


def capture_stages(cursor, statement, tree, columns, dependencies, create_dataset, created):
    # Stages read their inputs and earlier stages, which stay unchanged during the capture.
    token = identity_bounds.set({})
    try:
        return capture(cursor, statement, tree, columns, dependencies, create_dataset, created)
    finally:
        identity_bounds.reset(token)


def capture(cursor, statement, tree, columns, dependencies, create_dataset, created):
    if (is_volatile(tree) and not volatile_cte(tree)) or any(d.disk for d in dependencies.values()):
        return None
    tables = dict(dependencies)
    stages, commands = [], []
    start = len(created)

    def plan_for(query, name):
        text = sql(query)
        params = {p.name: statement["bindings"][p.name] for p in query.find_all(exp.Placeholder)}
        inputs = {t.name: tables[t.name] for t in query.find_all(exp.Table) if not generator(t)}
        plan = plan_materialization(cursor, {"table": name, "sql": text, "bindings": params}, inputs)
        names = [identifier_key(c["name"]) for c in plan["columns"]]
        if len(names) != len(set(names)):
            raise Unsupported
        return plan, text, params, inputs

    def store(query, label, *, materialized=False, view_only=False, executed=None):
        """Retain one stage. `executed` maps the plan to the SELECT actually stored: a subset
        of the recorded query's rows, each keeping its captured witnesses."""
        if executed is None and star_select(query) and plain_table(query.args["from_"].this):
            return tables[query.args["from_"].this.name]
        name = uid("set_stage_")
        plan, text, params, inputs = plan_for(query, name)
        if executed is not None:
            plan["sql"] = f"CREATE TABLE {qi(plan['storage'])} AS {executed(plan)}"
        span = count = None
        if (
            executed is None
            and not materialized
            and not params
            and (identity := view_identity(cursor, query, plan, inputs))
        ):
            row_id, span = identity
            storage, mapping, private, public_view = projection_view(plan, name, row_id)
            public = plan["columns"]
            cursor.execute(private)
            created.append((name, storage))
            cursor.execute(public_view)
            commands.extend([private, public_view])
        elif view_only:
            raise Unsupported
        else:
            storage = plan["storage"]
            # CREATE TABLE AS returns the number of rows it stored.
            (count,) = cursor.execute(plan["sql"], params).fetchone()
            created.append((name, storage))
            public, mapping, views = publish_view(cursor, name, plan)
            commands.extend([plan["sql"], *views])
        # A scalar projection over one retained input preserves its exact count.
        if span is not None and isinstance(query, exp.Select) and not query.args.get("where"):
            count = next(iter(inputs.values())).count
        elif count is None:
            count = cursor.execute(f"SELECT count(*) FROM {qi(name)}").fetchone()[0]
        data = create_dataset(
            label,
            name,
            public,
            storage,
            count=count,
            query=text,
            bindings=params,
            labels=statement.get("variable_bindings", {}),
            dependencies={key: d.id for key, d in inputs.items()},
            pivot_labels=plan.get("pivot_labels"),
            row_span=span,
            column_map=mapping,
            witnesses=plan["witnesses"],
            groups=plan["groups"],
            volatile_values=plan.get("volatile_values", []),
            volatile_branches=plan.get("volatile_branches", {}),
            append_boundary=plan.get("append_boundary"),
        )
        tables[name] = data
        stages.append(data)
        return data

    def read(data):
        return exp.select("*").from_(exp.to_table(data.table))

    def renamed(data, names, label):
        if not names or names == [c["name"] for c in data.columns][: len(names)]:
            return data
        if len(names) > len(data.columns):
            raise Unsupported
        fields = [
            exp.column(c["name"], quoted=True).as_(names[i] if i < len(names) else c["name"], quoted=True)
            for i, c in enumerate(data.columns)
        ]
        return store(exp.select(*fields).from_(exp.to_table(data.table)), label)

    def named(query, names):
        """Name a filter's outputs in place rather than in a separate renaming stage.

        DuckDB binds an unqualified name to an input column before a SELECT alias.
        When every unqualified reference names an input column, the new aliases
        cannot capture a reference.
        """
        if (
            not names
            or not isinstance(query, exp.Select)
            or not only(query, "expressions", "from_", "joins", "where")
            or len(query.expressions) != len(names)
            or any(e.is_star or e.find(exp.Columns, exp.Unnest, exp.Explode) for e in query.expressions)
            or any(isinstance(n, exp.Query) and n is not query for n in query.walk())
        ):
            return query
        sources = [node.this for node in [query.args.get("from_"), *query.args.get("joins", [])] if node]
        if not all(plain_table(s) and s.name in tables for s in sources):
            return query
        known = {identifier_key(c["name"]) for s in sources for c in tables[s.name].columns}
        if any(not c.table and identifier_key(c.name) not in known for c in query.find_all(exp.Column)):
            return query
        query.set(
            "expressions",
            [e.unalias().as_(n, quoted=True) for e, n in zip(query.expressions, names, strict=True)],
        )
        return query

    def discard(data):
        """Drop an empty or unread stage so that it retains no memory."""
        stages.remove(data)
        tables.pop(data.table, None)
        index = next(i for i, (table, _) in enumerate(created) if table == data.table)
        drop_relations(cursor, *created.pop(index))

    def recursion(cte, scope):
        """Retain the occurrences of each iteration that DuckDB carries forward.

        UNION ALL keeps every candidate. UNION keeps the occurrences of tuples absent
        from every earlier iteration, so a result tuple traces to its first iteration.
        USING KEY stores the candidates and, when they differ, the rows carried forward:
        the last candidate of each key, and under UNION only when it changes the key's row.
        The result keeps each key's last carried row. Equal occurrences within one
        iteration stay as separate rows; a DISTINCT stage forwards them once.
        """
        if tree.find(exp.Limit):
            # DuckDB may stop consuming the recursion before its working table is empty.
            raise Unsupported
        seed, term, reference = recursive_member(cte, column_dependencies=True)
        mode = recursion_mode(cte, seed)
        if mode.dedup:
            binary_text(cursor, tree, tables)
        unique_keys = keeps_keys(term, reference, cte.alias_column_names or seed.named_selects, mode.keys)
        seed = named(lower(seed.copy(), scope), cte.alias_column_names)
        level = store(seed, cte.alias + " seed", materialized=True)
        level = renamed(level, cte.alias_column_names, cte.alias)
        survivors = Survivors(cursor, mode, store, read, discard, unique_keys=unique_keys)
        try:
            current = survivors.forward(level)
            # Bound speculative stage capture. Deeper queries run natively.
            for depth in range(1, 33):
                step = term.copy()
                source = next(t for t in step.find_all(exp.Table) if identifier_key(t.name) == reference)
                table = exp.alias_(exp.to_table(current.table), source.alias_or_name, table=True, quoted=True)
                source.replace(table)
                names = [c["name"] for c in current.columns]
                step = named(lower(step, scope), names)
                stored = store(
                    step, f"{cte.alias} iteration {depth}", materialized=True, executed=survivors.unseen
                )
                if [c["type"] for c in stored.columns] != [c["type"] for c in current.columns]:
                    raise Unsupported
                if not stored.count:
                    discard(stored)
                    break
                level = renamed(stored, names, cte.alias)
                following = survivors.forward(level)
                if following is None:
                    # Every candidate repeats its key's row: nothing reads this iteration.
                    discard(level)
                    if stored is not level:
                        discard(stored)
                    break
                current = following
            else:
                raise Unsupported
            combined = read(survivors.forwarded[0])
            for data in survivors.forwarded[1:]:
                combined = combined.union(read(data), distinct=False, copy=False)
            union = store(combined, cte.alias)
            return survivors.result(union, cte.alias)
        finally:
            survivors.close()

    def push_window_filter(query, scope):
        """Evaluate an outer filter on a ranking output as QUALIFY of its stage.

        Stored before the filter, a "first rows per key" window keeps every input
        row and loses DuckDB's top-N plan. WHERE and QUALIFY both keep TRUE rows,
        so the stage only needs a single reference and no LIMIT after the window.
        The outer filter stays in place and keeps every retained row.
        """
        where = query.args.get("where")
        if not where or query.args.get("joins") or not query.args.get("from_"):
            return
        source = query.args["from_"].this
        if isinstance(source, exp.Subquery) and only(source, "this", "alias"):
            inner = source.this
        elif isinstance(source, exp.Table) and (reference := scope.get(identifier_key(source.name))):
            cte, _, recursive, data = reference
            name = identifier_key(cte.alias)
            if (
                recursive
                or data is not None
                or sum(identifier_key(t.name) == name for t in tree.find_all(exp.Table)) != 1
            ):
                return
            inner = cte.this
        else:
            return
        if (
            source.alias_column_names
            or not isinstance(inner, exp.Select)
            or not only(inner, "expressions", "from_", "joins", "where", "group", "having", "qualify")
        ):
            return
        outputs = {}
        for field in inner.expressions:
            outputs.setdefault(identifier_key(field.alias_or_name), []).append(field)
        windows = {
            name: fields[0].unalias()
            for name, fields in outputs.items()
            if len(fields) == 1
            and isinstance(fields[0], exp.Alias)
            and fields[0].find(exp.Window)
            # Keep the native top-N optimization for filters on a projected rank.
            and all(isinstance(w.this, RANKING) for w in fields[0].find_all(exp.Window))
        }
        owner = identifier_key(source.alias_or_name)
        pushed = []
        for part in where.this.flatten() if isinstance(where.this, exp.And) else [where.this]:
            columns = list(part.find_all(exp.Column))
            if (
                not columns
                or part.find(exp.Query, exp.Window, exp.AggFunc)
                or any(
                    identifier_key(c.name) not in windows or (c.table and identifier_key(c.table) != owner)
                    for c in columns
                )
            ):
                continue
            # Repeat the window rather than its alias: an input column of the
            # same name would take precedence over the alias in QUALIFY.
            pushed.append(
                part.copy().transform(
                    lambda n: (
                        exp.Paren(this=windows[identifier_key(n.name)].copy())
                        if isinstance(n, exp.Column)
                        else n
                    )
                )
            )
        if pushed:
            existing = inner.args.get("qualify")
            inner.set("qualify", exp.Qualify(this=exp.and_(*([existing.this] if existing else []), *pushed)))

    def lower(query, scope):
        if isinstance(query, exp.Subquery):
            if not only(query, "this", "alias"):
                raise Unsupported
            return lower(query.this, scope)
        scope = dict(scope)
        if with_ := query.args.get("with_"):
            query.set("with_", None)
            for cte in with_.expressions:
                # Resolve only referenced CTEs, with the preceding definitions in scope.
                name = identifier_key(cte.alias)
                recursive = with_.args.get("recursive") and any(
                    identifier_key(t.name) == name for t in cte.this.find_all(exp.Table)
                )
                scope[name] = [cte, dict(scope), recursive, None]
        if not scope and query.args.get("joins"):
            schema = {n: [c["name"] for c in d.columns] for n, d in tables.items()}
            if split := split_expansion(query, schema):
                inner, original, outer, _ = split
                data = store(inner, "expansion")
                alias = original.alias_or_name
                outer.args["from_"].set(
                    "this", exp.alias_(exp.to_table(data.table), alias, table=True, quoted=True)
                )
                return outer
        shape = reshape_input(query)
        if shape:
            source, operation = shape
            if direct_reshape(query, tables) and not any(
                identifier_key(t.name) in scope for t in source.find_all(exp.Table)
            ):
                return query
            operand = source.copy()
            operand.set("pivots", None)
            child = lower(exp.select("*").from_(operand), scope)
            data = store(child, "reshape input")
            table = exp.to_table(data.table)
            if operation is query:
                operation.set("this", table)
            else:
                table.set("pivots", [operation.copy()])
                source.replace(table)
            return query
        if isinstance(query, exp.Select) and query.args.get("from_"):
            source = query.args["from_"].this
            if pivots := source.args.get("pivots"):
                reshaped = exp.select("*").from_(source.copy())
                if not reshape_input(reshaped):
                    raise Unsupported
                data = store(lower(reshaped, scope), "reshape")
                table = exp.to_table(data.table)
                if alias := pivots[0].alias or source.alias_or_name:
                    table = exp.alias_(table, alias, table=True, quoted=True)
                source.replace(table)
        if isinstance(query, exp.SetOperation):
            if not only(query, "this", "expression", "distinct", "by_name", "order", "limit", "offset"):
                raise Unsupported
            children = []
            for label, operand in set_branches(query):
                child = lower(operand, scope)
                data = store(child, label)
                children.append((child, data))
                operand.replace(read(data))
            if isinstance(query, exp.Union):
                # DuckDB binds a chain of UNIONs together. Freezing an intermediate
                # cast can turn e.g. TRUE into '1' instead of 'true'.
                for child, data in children:
                    if isinstance(child, exp.Union):
                        parent_plan, _, _, _ = plan_for(query, uid("schema_"))
                        types = {identifier_key(c["name"]): c["type"] for c in parent_plan["columns"]}
                        expected = list(types.values())
                        if query.args.get("by_name"):
                            expected = [types[identifier_key(c["name"])] for c in data.columns]
                        if [c["type"] for c in data.columns] != expected:
                            raise Unsupported
            return query
        if not isinstance(query, exp.Select) or not only(
            query,
            "expressions",
            "from_",
            "joins",
            "where",
            "order",
            "limit",
            "offset",
            "group",
            "having",
            "distinct",
            "qualify",
        ):
            raise Unsupported
        if query.find(exp.Lateral):
            schema = {name: {c["name"]: c["type"] for c in d.columns} for name, d in tables.items()}
            query = inline_lateral(query, schema)
        push_window_filter(query, scope)
        sources = [node.this for node in [query.args.get("from_"), *query.args.get("joins", [])] if node]
        for source in sources:
            lower_source(source, scope)
        if any(isinstance(n, exp.Query) and n is not query for n in query.walk()):
            for inner in query.find_all(exp.Select):
                if inner is not query and (source := inner.args.get("from_")):
                    if inner.args.get("with_"):
                        raise Unsupported
                    lower_source(source.this, scope)
            return capture_subqueries(query, tables, store, cursor)
        return query

    def lower_source(source, scope):
        if isinstance(source, exp.Subquery):
            data = store(lower(source, scope), source.alias_or_name or "subquery")
        elif (
            isinstance(source, exp.Table)
            and isinstance(source.this, exp.Identifier)
            and only(source, "this", "alias")
        ):
            reference = scope.get(identifier_key(source.name))
            if reference is None:
                if source.name not in tables:
                    raise Unsupported
                if not source.alias_column_names:
                    return
                data = tables[source.name]
            else:
                cte, preceding, recursive, data = reference
                if data is None:
                    if recursive:
                        data = recursion(cte, preceding)
                    else:
                        # A deterministic projection view preserves inline evaluation
                        # and adds no retained intermediate table, even on repeated reads.
                        data = store(
                            lower(cte.this.copy(), preceding),
                            cte.alias,
                            view_only=cte.args.get("materialized") is False,
                        )
                        data = renamed(data, cte.alias_column_names, cte.alias)
                    reference[3] = data
        else:
            raise Unsupported
        data = renamed(data, source.alias_column_names, source.alias_or_name)
        table = exp.to_table(data.table)
        if source.alias_or_name:
            table = exp.alias_(table, source.alias_or_name, table=True, quoted=True)
        source.replace(table)

    try:
        query = lower(tree.copy(), {})
        if isinstance(query, exp.Select) and len(tree.expressions) == len(query.expressions) == len(columns):
            # Qualification invents a label for a scalar subquery without AS.
            # DuckDB exposes the original expression text as its public column.
            for original, field, column in zip(tree.expressions, query.expressions, columns, strict=True):
                if not original.alias and original.find(exp.Subquery):
                    field.replace(field.unalias().copy().as_(column["name"], quoted=True))
        plan, text, params, _ = plan_for(query, statement["table"])
        if plan["columns"] != columns:
            raise Unsupported
        plan.update(set_query=text, stage_bindings=params, stages=stages, stage_sql=commands)
        return plan
    except (duckdb.InterruptException, Problem):
        raise
    except Exception as error:
        if not isinstance(
            error, (Unsupported, KeyError, ValueError, sqlglot.errors.SqlglotError, duckdb.Error)
        ):
            logging.getLogger(__name__).warning(
                "Composed capture failed; the statement runs without it", exc_info=True
            )
        # Run the original statement when binding the split form changes its contract.
        for table, storage in reversed(created[start:]):
            drop_relations(cursor, table, storage)
        del created[start:]
        return None
