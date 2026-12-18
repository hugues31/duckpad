"""Private storage and row witnesses, separate from the public SQL relation.

Only SELECTs with a proven cardinality-preserving augmentation
receive hidden witnesses, and only when DuckDB binds the augmented query to the
original columns. A witness is an INTEGER when every identity it can hold fits in
32 bits. Set operations other than an append keep their native query.
Public views expose exactly the original columns, including a user column named
rowid. Hidden storage identities never become inputs to SELECT *.
"""

import logging
from contextvars import ContextVar

import duckdb
import sqlglot
from sqlglot import exp

from .element_positions import capture_position
from .expansion_sql import compiled_columns, public_order, split_expansion
from .lateral_sql import lateral_read
from .nested_sql import nested_read
from .projection import capture_projection, dataset_projection, expanding
from .reshape import dedup_window, filtering_join, identifier_key, reshape_input, set_inputs
from .reshape_columns import (
    CATEGORY_TERMS,
    UnpivotColumns,
    UnsupportedReshape,
    columns_in,
    direct_input,
    resolve_layout,
    unalias,
)
from .sql_groups import grouping_keys, grouping_mask, parse_query
from .sql_windows import NAVIGATION, capture_frame_order, capture_navigation, qualify_query
from .sqlast import (
    expand_group_by_all,
    has_expanding_macro,
    has_filtering_join,
    has_grouping_sets,
    is_volatile,
    nested_reads,
    sql,
)
from .util import Problem, qi, uid
from .volatile import capture_values, draw_sum, scalar_projection, volatile_cte

MASK_TYPES = ((8, "UTINYINT"), (16, "USMALLINT"), (32, "UINTEGER"), (64, "UBIGINT"))


def plan_materialization(cursor, statement, dependencies, instrument=True, compose=None):
    query, bindings = statement["sql"], statement["bindings"]
    storage = statement["table"] + "_storage"
    if not instrument:
        return _plan(storage, None, query)
    columns = [{"name": c[0], "type": c[1]} for c in cursor.execute("DESCRIBE " + query, bindings).fetchall()]
    try:
        return instrumented_plan(cursor, query, bindings, storage, columns, dependencies, compose)
    except (duckdb.InterruptException, Problem):
        raise
    except Exception:
        # Unsupported lineage never changes query results: the statement runs as written.
        logging.getLogger(__name__).warning(
            "Lineage capture failed; the statement runs without it", exc_info=True
        )
        return _plan(storage, columns, query)


def instrumented_plan(cursor, query, bindings, storage, columns, dependencies, compose):
    """Hidden witnesses and group keys, for the rewrites that prove they keep the query's results."""
    witnesses, groups = {}, {}
    tree = parse_query(query)
    try:
        compiled = compiled_columns(tree, dependencies, columns)
    except UnsupportedReshape:
        return _plan(storage, columns, query)
    selectors = compiled is not tree
    tree = compiled
    volatile = is_volatile(tree)
    if compose and not volatile and tree.args.get("joins") and expanding(tree):
        schema = {n: [c["name"] for c in d.columns] for n, d in dependencies.items()}
        if split_expansion(tree, schema) and (plan := compose(tree, columns)):
            return plan
    if (
        compose
        and (not volatile or volatile_cte(tree))
        and (
            (tree.find(exp.SetOperation) and not set_inputs(tree, dependencies))
            or (tree.find(exp.Pivot) and not direct_reshape(tree, dependencies))
            or (dependencies and tree.find(exp.With, exp.Subquery, exp.Exists))
        )
        and (composed := compose(tree, columns))
    ):
        return composed
    if dependencies and nested_reads(tree, exp.Subquery, exp.Exists):
        nested = nested_plan(cursor, tree, dependencies, storage, columns, bindings)
        if nested:
            return nested
    aggregate_draws = volatile and draw_sum(tree)
    if volatile and not aggregate_draws and not scalar_projection(tree):
        return _plan(storage, columns, query)
    if isinstance(tree, exp.SetOperation):
        plan = _plan(storage, columns, query)
        inputs = set_inputs(tree, dependencies)
        # Distinct operations compare whole tuples, and INTERSECT ALL and EXCEPT ALL pair
        # equal occurrences by their order when they are traced: only an append records
        # which input occurrence supplied each row.
        if (
            not isinstance(tree, exp.Union)
            or tree.args.get("distinct") is not False
            or not inputs
            or any(d.disk for d in inputs.values())
        ):
            return plan
        if (
            len(inputs) == 2
            and all(d.row_span is None for d in inputs.values())
            and not any(tree.args.get(k) for k in ("order", "limit", "offset"))
            and cursor.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0]
        ):
            plan["append_boundary"] = inputs["left"].count
            return plan
        augmented, witnesses = set_occurrences(cursor, tree, inputs, columns)
        if _binds_columns(cursor, augmented, bindings, columns, len(columns) + len(witnesses)):
            return _plan(storage, columns, augmented, witnesses)
        return plan
    if shape := reshape_input(tree):
        plan = _plan(storage, columns, query)
        if not is_volatile(tree):
            try:
                data, spec = resolve_layout(shape, dependencies)
                return reshape_plan(cursor, tree, spec, data, plan, bindings)
            except duckdb.InterruptException:
                raise
            except (UnsupportedReshape, KeyError, duckdb.Error):
                pass
        return plan
    if expanding(tree):
        plan = _plan(storage, columns, query)
        try:
            layout = dataset_projection(tree, dependencies, columns)
            if layout.table is None:
                return plan
            data = dependencies[layout.table]
            hidden = uid("__dp_witness_")
            original = tree.args["from_"].this
            inputs = witness_source(
                data, [c["name"] for c in data.columns], hidden, stored_identity(identity_type(cursor, data))
            )
            augmented = capture_projection(tree, [c["name"] for c in data.columns], hidden)
            augmented = augmented.from_(f"{inputs} AS {qi(original.alias_or_name)}", dialect="duckdb")
            public_order(augmented, len(columns))
            augmented.append("expressions", exp.column(hidden, table=original.alias_or_name, quoted=True))
            witness = {"column": hidden, "dataset": data.id}
            capture_position(cursor, augmented, layout, data, witness, bindings)
            statement_sql = sql(augmented)
            if _binds_columns(
                cursor, statement_sql, bindings, columns, len(columns) + 1 + int("position" in witness)
            ):
                return _plan(storage, columns, statement_sql, {"input": witness})
        except duckdb.InterruptException:
            raise
        except (UnsupportedReshape, sqlglot.errors.SqlglotError, ValueError, duckdb.Error):
            pass
        return plan
    occurrence = winner_query(cursor, tree, dependencies)
    if occurrence:
        augmented, witnesses = occurrence
        if _binds_columns(cursor, augmented, bindings, columns, len(columns) + len(witnesses)):
            return _plan(storage, columns, augmented, witnesses)
        return _plan(storage, columns, query)
    filtering = has_filtering_join(tree)
    distinct = tree.args.get("distinct")
    distinct_on = distinct and distinct.args.get("on")
    eligible = (
        isinstance(tree, exp.Select)
        and not tree.args.get("with_")
        and (
            not distinct
            or (
                distinct_on
                and not tree.args.get("joins")
                and not tree.find(exp.AggFunc, exp.Group, exp.Window)
            )
        )
        and not (distinct_on and any(v.name.upper() == "ALL" for v in tree.find_all(exp.Var)))
        and not tree.find(exp.Subquery, exp.Pivot)
        and not nested_reads(tree, exp.Exists)
        and (not filtering or filtering_join(tree))
    )
    if eligible:
        tables = list(tree.find_all(exp.Table))
        eligible = all(t.name in dependencies for t in tables)
    if eligible:
        schema = {name: {c["name"]: c["type"] for c in data.columns} for name, data in dependencies.items()}
        try:
            augmented = expand_group_by_all(qualify_query(tree.copy(), schema))
            # Qualification may synthesize aliases; retain DuckDB's own names.
            augmented.set(
                "expressions",
                [
                    (e.this if isinstance(e, exp.Alias) else e).copy().as_(columns[i]["name"], quoted=True)
                    for i, e in enumerate(augmented.expressions)
                ],
            )
            aliases = {t.alias_or_name: dependencies[t.name] for t in augmented.find_all(exp.Table)}
            grouping = augmented.args.get("group")
            hidden_groups = False
            if grouping:
                keys = grouping_keys(grouping)
                projected = {}
                mask = None
                if keys and has_grouping_sets(grouping):
                    if len(keys) > 63:
                        # DuckDB limits GROUPING_ID to 63 arguments.
                        return _plan(storage, columns, query)
                    mask = grouping_mask(keys)
                    keys = [*keys, mask]
                # A unique public projection already stores this exact key.
                # CREATE TABLE can rename duplicate names, and storage renames rowid.
                names = [identifier_key(c["name"]) for c in columns]
                if len(names) == len(set(names)) == len(augmented.expressions):
                    projected = {
                        e.this: e.alias for e in augmented.expressions if identifier_key(e.alias) != "rowid"
                    }
                for key in keys:
                    name = projected.get(key)
                    if name is None:
                        hidden_groups = True
                        name = uid("__dp_group_")
                        stored = key
                        if key is mask:
                            # GROUPING_ID is a BIGINT; its bits fit the narrowest unsigned integer.
                            width = next(t for n, t in MASK_TYPES if len(keys) - 1 <= n)
                            stored = exp.cast(key, exp.DataType.build(width, dialect="duckdb"))
                        augmented.append("expressions", stored.as_(name, quoted=True))
                    groups[sql(key)] = name
            elif not grouping and not outer_aggregates(augmented):
                witnesses = {
                    alias: {"column": uid("__dp_witness_"), "dataset": data.id}
                    for alias, data in aliases.items()
                    if not filtering or alias == augmented.args["from_"].this.alias_or_name
                }
            selector = None
            if len(aliases) == 1 and not witnesses and not distinct and not volatile:
                selector = selected_aggregate(augmented)
            if witnesses or hidden_groups or volatile or selector:
                # Rewrite original rowid columns before appending physical rowids.
                to_physical(augmented, dependencies)
                # One scan per input, even when a self-join reads it under two aliases.
                types = {}
                kinds = {}
                aligned = (volatile or selectors) and aligned_rows(cursor, augmented, aliases)
                for alias, witness in witnesses.items():
                    if aligned:
                        # Output row i is input row i: its own rowid is the witness, with no stored column.
                        witness["column"] = "rowid"
                        continue
                    data = aliases[alias]
                    types[data.id] = types.get(data.id) or identity_type(cursor, data)
                    kinds[alias] = types[data.id]
                    rowid = stored_identity(kinds[alias], exp.column("rowid", table=alias))
                    augmented.append("expressions", rowid.as_(witness["column"], quoted=True))
                if witnesses and augmented.find(exp.WindowSpec):
                    augmented = capture_frame_order(cursor, augmented, aliases, witnesses)
                if witnesses and augmented.find(*NAVIGATION):
                    augmented = capture_navigation(cursor, augmented, aliases, witnesses, kinds)
                if volatile and not aggregate_draws:
                    if not scalar_projection(augmented) or any(
                        v.name.upper() == "ALL" for v in augmented.find_all(exp.Var)
                    ):
                        return _plan(storage, columns, query)
                    augmented, captures, choices = capture_values(augmented, columns)
                if selector:
                    index, aggregate = selector
                    alias, data = next(iter(aliases.items()))
                    hidden = uid("__dp_choice_")
                    capture_choice(augmented, index, aggregate, alias, identity_type(cursor, data), hidden)
                    witnesses[str(index)] = {"column": hidden, "dataset": data.id, "selector": True}
                instrumented = sql(augmented)
                if _binds_columns(cursor, instrumented, bindings, columns, len(augmented.expressions)):
                    if selectors and aligned and not volatile:
                        return _plan(storage, columns, query, witnesses, groups)
                    if volatile:
                        plan = _plan(storage, columns, instrumented, witnesses, groups)
                        if not aggregate_draws:
                            plan.update(volatile_values=captures, volatile_branches=choices)
                        return plan
                    query = instrumented
                else:
                    # Losing this node's lineage is better than publishing shifted columns.
                    witnesses, groups = {}, {}
        except (sqlglot.errors.SqlglotError, KeyError, IndexError, ValueError):
            witnesses, groups = {}, {}
    return _plan(storage, columns, query, witnesses, groups)


def nested_plan(cursor, tree, dependencies, storage, columns, bindings):
    """Append the outer identity while preserving the original subquery and its native plan."""
    if any(data.disk for data in dependencies.values()):
        return None
    schema = {name: {c["name"]: c["type"] for c in data.columns} for name, data in dependencies.items()}
    try:
        qualified = qualify_query(tree.copy(), schema)
        lateral = lateral_read(qualified)
        nested = lateral or nested_read(qualified)
        if not nested or len(columns) != len(qualified.expressions):
            return None
        data = dependencies[nested.outer.name]
        alias = nested.outer.alias_or_name
        if identity_type(cursor, data) != "INTEGER":
            return None
        to_physical(qualified, dependencies)
        if lateral and not lateral.aggregate:
            lateral.break_ties()
        hidden = uid("__dp_witness_")
        rowid = stored_identity("INTEGER", exp.column("rowid", table=alias))
        qualified.set(
            "expressions",
            [
                e.unalias().as_(c["name"], quoted=True)
                for e, c in zip(qualified.expressions, columns, strict=True)
            ],
        )
        qualified.append("expressions", rowid.as_(hidden, quoted=True))
        augmented = sql(qualified)
        if _binds_columns(cursor, augmented, bindings, columns, len(columns) + 1):
            return _plan(
                storage, columns, augmented, {alias: {"column": hidden, "dataset": data.id, "nested": True}}
            )
    except (sqlglot.errors.SqlglotError, KeyError, ValueError):
        pass
    return None


def selected_aggregate(tree):
    """One direct selection per output row fits the single-identity storage budget."""
    found = []
    for index, field in enumerate(tree.expressions):
        term = field.unalias()
        while isinstance(term, (exp.IgnoreNulls, exp.Filter)):
            term = term.this
        if isinstance(term, (exp.First, exp.Last, exp.AnyValue)) or (
            isinstance(term, (exp.ArgMax, exp.ArgMin))
            and term.args.get("count") in (None, exp.Literal.number(1))
        ):
            arg = term.this.this if isinstance(term.this, exp.Order) else term.this
            if not isinstance(arg, exp.Column):
                continue
            found.append((index, term))
    if len(found) != 1:
        return None
    index, term = found[0]
    # HAVING or another expression can reference the same native aggregate.
    # Preserve its shared result when replacing only the projected expression would split it.
    if any(other is not term and other == term for other in tree.find_all(type(term))):
        return None
    return index, term


def capture_choice(tree, index, aggregate, alias, kind, hidden):
    """DuckDB chooses the value and row ID as one aggregate argument."""
    field = tree.expressions[index]
    arg = aggregate.this.this if isinstance(aggregate.this, exp.Order) else aggregate.this
    identity = stored_identity(kind, exp.column("rowid", table=alias))
    # A struct with a NULL field is non-NULL. Pass a NULL struct for ignored inputs.
    value = sql(arg)
    pair = f"struct_pack(cell := {value}, rid := {sql(identity)})"
    if not isinstance(aggregate, (exp.First, exp.Last)) or aggregate.find_ancestor(exp.IgnoreNulls):
        pair = f"CASE WHEN {value} IS NOT NULL THEN {pair} END"
    arg.replace(sqlglot.parse_one(pair, read="duckdb"))
    chosen = sql(field.unalias())
    if aggregate.args.get("count") is None:
        public, private = f"({chosen}).cell", f"({chosen}).rid"
    else:
        public, private = f"list_transform({chosen}, lambda x: x.cell)", f"({chosen})[1].rid"
    field.set("this", sqlglot.parse_one(public, read="duckdb"))
    tree.append("expressions", sqlglot.parse_one(private, read="duckdb").as_(hidden, quoted=True))


def aligned_rows(cursor, select, aliases):
    """Whether the CTAS of `select` stores input row i at output rowid i.

    An insertion-ordered CTAS writes the rows of one base table, read without
    filters, joins, ordering, deduplication, windows, sampling or expansion, in
    their scan (rowid) order.
    The input's rowids must be exactly 0..count-1, as for any committed CTAS.
    """
    if (
        len(aliases) != 1
        or any(
            select.args.get(k)
            for k in ("joins", "where", "order", "limit", "offset", "sample", "distinct", "qualify")
        )
        or select.find(exp.TableSample, exp.Explode, exp.Unnest, exp.Window)
        or has_expanding_macro(select)
    ):
        return False
    (data,) = aliases.values()
    if data.disk or data.row_span is not None:
        return False
    try:
        relation = qi(data.relation)
        return bool(
            cursor.execute(
                "SELECT current_setting('preserve_insertion_order') "
                "AND EXISTS (SELECT 1 FROM duckdb_tables() WHERE table_name = ?) "
                f"AND (SELECT coalesce(max(rowid), -1) + 1 FROM {relation}) = ?",
                [data.relation, data.count],
            ).fetchone()[0]
        )
    except duckdb.InterruptException:
        raise
    except duckdb.Error:
        return False


def set_occurrences(cursor, tree, inputs, columns):
    """Carry the input occurrence of each appended row, after DuckDB aligns the operands.

    Each input has its own identity column, NULL in the rows of the other inputs.
    """
    witnesses = {side: {"dataset": data.id, "column": uid("__dp_witness_")} for side, data in inputs.items()}
    kinds = {side: identity_type(cursor, data) for side, data in inputs.items()}
    branches = []
    for side, data in inputs.items():
        fields = [f"{qi(data.stored(c['name']))} AS {qi(c['name'])}" for c in data.columns]
        fields.extend(
            f"{stored_identity(kinds[key]) if side == key else 'NULL::' + kinds[key]} AS {qi(w['column'])}"
            for key, w in witnesses.items()
        )
        branches.append(f"SELECT {', '.join(fields)} FROM {qi(data.relation)}")
    union = " UNION ALL BY NAME " if tree.args.get("by_name") else " UNION ALL "
    # BY NAME appends right-only fields after the left witness columns.
    fields = [qi(c["name"]) for c in columns] + [qi(w["column"]) for w in witnesses.values()]
    query = f"SELECT {', '.join(fields)} FROM ({union.join(branches)}) u"
    for clause in ("order", "limit", "offset"):
        if tree.args.get(clause):
            query += " " + sql(tree.args[clause])
    return query, witnesses


def direct_reshape(tree, dependencies):
    shape = reshape_input(tree)
    if shape:
        try:
            table, _ = direct_input(shape[0])
            return table.name in dependencies
        except UnsupportedReshape:
            pass
    return False


def witness_source(data, names, hidden, rowid="rowid"):
    public = [f"{qi(data.stored(n))} AS {qi(n)}" for n in names]
    public.append(f"{rowid} AS {qi(hidden)}")
    return f"(SELECT {', '.join(public)} FROM {qi(data.relation)})"


# Row identities below this bound fit in an INTEGER.
INTEGER_IDENTITIES = 2**31
# Identity bounds by relation, while the relations read cannot change.
identity_bounds: ContextVar[dict[str, int] | None] = ContextVar("identity_bounds", default=None)


def identity_type(cursor, data):
    """INTEGER when every row identity of `data` fits in 32 bits, BIGINT otherwise."""
    bounds = identity_bounds.get()
    if data.row_span is not None:
        bound = data.row_span
    elif bounds is not None and data.relation in bounds:
        bound = bounds[data.relation]
    else:
        # A transaction-local table can have large rowids even when it has few rows.
        # Check the stored identities rather than the row count.
        try:
            bound = cursor.execute(
                f"SELECT coalesce(max(rowid), -1) + 1 FROM {qi(data.relation)}"
            ).fetchone()[0]
        except duckdb.InterruptException:
            raise
        except duckdb.Error:
            return "BIGINT"
        if bounds is not None:
            bounds[data.relation] = bound
    return narrowest_identity(bound)


def narrowest_identity(bound):
    """The type of row identities below an exclusive upper bound: 4 bytes per row instead of 8 when possible."""
    return "INTEGER" if bound <= INTEGER_IDENTITIES else "BIGINT"


def stored_identity(kind, rowid="rowid"):
    """A row identity narrowed to `kind`, as SQL text or as an expression."""
    if kind == "BIGINT":
        return rowid
    return exp.cast(rowid, kind) if isinstance(rowid, exp.Expression) else f"CAST({rowid} AS {kind})"


def first_pivot_query(cursor, spec, axes, data, columns):
    """FIRST selects a struct containing both the value and its physical row.

    Ties and a selected NULL keep the identity from this execution. Native
    PIVOT groups and arranges the measures before the private IDs are unpacked.
    """
    hidden = uid("__dp_row_")
    used = {identifier_key(n) for e in [*(c for c, _ in spec.axes), *spec.measures] for n in columns_in(e)}
    used.update(identifier_key(n) for n in spec.groups)
    source = witness_source(
        data,
        [c["name"] for c in data.columns if identifier_key(c["name"]) in used],
        hidden,
        stored_identity(identity_type(cursor, data)),
    )
    measures = []
    for i, measure in enumerate(spec.measures):
        agg = unalias(measure).copy()
        if isinstance(agg, exp.First):
            target = agg.this.this if isinstance(agg.this, exp.Order) else agg.this
            pair = f"struct_pack(cell := {sql(target)}, rid := {qi(hidden)})"
            target.replace(sqlglot.parse_one(pair, read="duckdb"))
        measures.append(f"{sql(agg)} AS {qi(f'm{i}')}")
    pivot_sql = f"PIVOT {source} ON {', '.join(sql(axis) for axis in axes)} USING {', '.join(measures)}"
    if spec.groups:
        pivot_sql += " GROUP BY " + ", ".join(qi(n) for n in spec.groups)

    positions = [qi(uid("__dp_field_")) for _ in columns]
    fields, private, witnesses = [], [], {}
    for i, (position, column) in enumerate(zip(positions, columns, strict=True)):
        name = column["name"]
        if i >= len(spec.groups) and isinstance(
            unalias(spec.measures[(i - len(spec.groups)) % len(spec.measures)]), exp.First
        ):
            witness = uid("__dp_first_")
            witnesses[name] = {"column": witness, "dataset": data.id}
            private.append(f"{position}.rid AS {qi(witness)}")
            position += ".cell"
        fields.append(f"{position} AS {qi(name)}")
    return f"SELECT {', '.join(fields + private)} FROM ({pivot_sql}) p({', '.join(positions)})", witnesses


def reshape_plan(cursor, tree, spec, data, plan, bindings):
    columns = plan["columns"]
    if isinstance(spec, UnpivotColumns):
        # Resolve COLUMNS against the original schema, before adding the private row.
        hidden = uid("__dp_row_")
        used = {identifier_key(n) for _, terms in spec.entries for e in terms for n in columns_in(e)}
        names = [*spec.retained, *(c["name"] for c in data.columns if identifier_key(c["name"]) in used)]
        source = witness_source(data, names, hidden, stored_identity(identity_type(cursor, data)))
        entries = ", ".join(
            f"{sql(terms[0] if len(terms) == 1 else exp.Tuple(expressions=terms))} AS {qi(label)}"
            for label, terms in spec.entries
        )
        values = ", ".join(qi(name) for name in spec.values)
        if len(spec.values) > 1:
            values = f"({values})"
        nulls = "INCLUDE NULLS" if spec.include_nulls else ""
        clause = f"UNPIVOT {nulls} ({values} FOR {qi(spec.label)} IN ({entries}))"
        query = f"SELECT * EXCLUDE ({qi(hidden)}), {qi(hidden)} FROM {source} {clause}"
        witnesses = {"input": {"column": hidden, "dataset": data.id}}
    else:
        axes = []
        discovered = spec.discover(cursor, data.table, bindings)
        for (term, buckets), labels in zip(spec.axes, discovered, strict=True):
            buckets = buckets or [exp.Literal.string(v) for v in labels]
            if not buckets:
                return plan
            axis = term.copy() if isinstance(term, CATEGORY_TERMS) else exp.paren(term.copy())
            axes.append(exp.In(this=axis, expressions=[v.copy() for v in buckets]))
        if any(discovered):
            fixed = tree.copy()
            fixed.set("expressions", axes)
            query = sql(fixed)
            if not _binds_columns(cursor, query, bindings, columns, len(columns)):
                return plan
            plan = _plan(plan["storage"], columns, query)
        # A multi-axis schema already identifies the populated column positions.
        # Reconstruct tuples from the immutable input only when a cell is opened.
        plan["pivot_labels"] = discovered[0] if len(discovered) == 1 else []
        if not any(isinstance(unalias(m), exp.First) for m in spec.measures):
            return plan
        if len(columns) != len(spec.groups) + len(spec.labels(discovered)) * len(spec.measures):
            return plan
        query, witnesses = first_pivot_query(cursor, spec, axes, data, columns)
    for clause in ("order", "limit", "offset"):
        if tree.args.get(clause):
            query += " " + sql(tree.args[clause])
    if _binds_columns(cursor, query, bindings, columns, len(columns) + len(witnesses)):
        return _plan(plan["storage"], columns, query, witnesses) | {"pivot_labels": plan.get("pivot_labels")}
    return plan


def winner_query(cursor, tree, dependencies):
    """Carry the winning source row alongside the public values."""
    if dedup_window(tree) is None:
        return None
    table = tree.args["from_"].this
    if table.name not in dependencies:
        return None
    clause = sql(tree.args["qualify"])
    data = dependencies[table.name]
    hidden = uid("__dp_witness_")
    source = witness_source(
        data, [c["name"] for c in data.columns], hidden, stored_identity(identity_type(cursor, data))
    )
    query = f"SELECT * EXCLUDE ({qi(hidden)}), {qi(hidden)} FROM {source} {clause}"
    return query, {"input": {"column": hidden, "dataset": data.id}}


def outer_aggregates(tree):
    """Aggregates computed by grouping rows, as opposed to aggregates evaluated inside a window."""
    return [a for a in tree.find_all(exp.AggFunc) if a.find_ancestor(exp.Window) is None]


def to_physical(tree, datasets):
    """Point a qualified query at physical storage in place; return its datasets by table alias.

    `datasets` maps table names to datasets. Tables read their dataset's storage, and public
    columns renamed in storage, such as a user column named rowid, read their stored name.
    """
    aliases = {t.alias_or_name: datasets[t.name] for t in tree.find_all(exp.Table)}
    stored_names = {
        alias: {identifier_key(c["name"]): data.stored(c["name"]) for c in data.columns}
        for alias, data in aliases.items()
    }
    for column in tree.find_all(exp.Column):
        stored = stored_names.get(column.table, {}).get(identifier_key(column.name))
        if stored is not None and stored != column.name:
            column.set("this", exp.to_identifier(stored, quoted=True))
    for table in tree.find_all(exp.Table):
        table.set("this", exp.to_identifier(datasets[table.name].relation, quoted=True))
    return aliases


def _binds_columns(cursor, query, bindings, columns, width):
    """Whether an instrumented query yields the original columns, then one per hidden alias.

    Positional aliases shift after an expression that expands to several columns, such
    as COLUMNS(...), struct.* or UNNEST(struct). Qualification can also rewrite valid
    DuckDB SQL into a query that no longer binds.
    """
    try:
        described = cursor.execute("DESCRIBE " + query, bindings).fetchall()
    except duckdb.InterruptException:
        raise
    except duckdb.Error:
        return False
    public = [{"name": c[0], "type": c[1]} for c in described[: len(columns)]]
    return public == columns and len(described) == width


def _plan(storage, columns, query, witnesses=None, groups=None):
    return {
        "storage": storage,
        "columns": columns,
        "query": query,
        "sql": f"CREATE TABLE {qi(storage)} AS {query}",
        "witnesses": witnesses or {},
        "groups": groups or {},
    }


def publish_view(cursor, table, plan):
    storage = plan["storage"]
    actual = cursor.execute(f"DESCRIBE {qi(storage)}").fetchall()
    if plan["columns"] is not None:
        actual = actual[: len(plan["columns"])]
    columns = [{"name": row[0], "type": row[1]} for row in actual]
    mapping = {}
    statements = []
    for column in columns:
        if column["name"].casefold() == "rowid":
            hidden = uid("__dp_user_")
            mapping[column["name"]] = hidden
            command = f"ALTER TABLE {qi(storage)} RENAME COLUMN {qi(column['name'])} TO {qi(hidden)}"
            cursor.execute(command)
            statements.append(command)
    command = public_view_sql(table, storage, columns, mapping)
    cursor.execute(command)
    statements.append(command)
    return columns, mapping, statements


def public_view_sql(table, storage, columns, mapping):
    projection = ", ".join(f"{qi(mapping.get(c['name'], c['name']))} AS {qi(c['name'])}" for c in columns)
    return f"CREATE VIEW {qi(table)} AS SELECT {projection} FROM {qi(storage)}"


def drop_dataset(cursor, dataset):
    if dataset.disk:
        cursor.execute(f"DROP VIEW IF EXISTS {qi(dataset.table)}")
        cursor.execute(f"DROP VIEW IF EXISTS {qi(dataset.storage)}")
    else:
        drop_relations(cursor, dataset.table, dataset.storage)


def drop_relations(cursor, view, storage):
    """Drop a published view and the private storage table behind it."""
    cursor.execute(f"DROP VIEW IF EXISTS {qi(view)}")
    cursor.execute(
        f"DROP {'VIEW' if storage.endswith(('_disk', '_projection')) else 'TABLE'} IF EXISTS {qi(storage)}"
    )


def collected_pass_through(query, inputs):
    """A plain projection of the complete union can stay a disk-backed relation."""
    tree = parse_query(query)
    if (
        not isinstance(tree, exp.Select)
        or len(tree.expressions) != 1
        or not isinstance(tree.expressions[0], exp.Star)
    ):
        return None
    if any(value for name, value in tree.args.items() if name not in ("expressions", "from_")):
        return None
    source = tree.args.get("from_")
    if not source or not isinstance(source.this, exp.Table):
        return None
    data = inputs.get(source.this.name)
    return data if data and data.disk and data.origins else None
