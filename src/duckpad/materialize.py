"""Private storage and row witnesses, separate from the public SQL relation.

Only deterministic SELECTs with a proven cardinality-preserving augmentation
receive hidden witnesses, and only when DuckDB binds the augmented query to the
original columns. DISTINCT set operations keep their native query.
Public views expose exactly the original columns, including a user column named
rowid. Hidden storage identities never become inputs to SELECT *.
"""

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

from .reshape import dedup_window, identifier_key, reshape_input, set_inputs, simple_column
from .sqlast import expand_group_by_all, has_filtering_join, has_grouping_sets, is_volatile, sql
from .util import qi, uid


def plan_materialization(cursor, statement, dependencies, instrument=True, compose=None):
    query, bindings = statement["sql"], statement["bindings"]
    storage = statement["table"] + "_storage"
    if not instrument:
        return _plan(storage, None, query)
    columns = [{"name": c[0], "type": c[1]} for c in cursor.execute("DESCRIBE " + query, bindings).fetchall()]
    witnesses, groups = {}, {}
    tree = sqlglot.parse_one(query, read="duckdb")
    if (
        compose
        and tree.find(exp.SetOperation)
        and not set_inputs(tree, dependencies)
        and (composed := compose(tree, columns))
    ):
        return composed
    if isinstance(tree, exp.SetOperation):
        plan = _plan(storage, columns, query)
        inputs = set_inputs(tree, dependencies)
        if tree.args.get("distinct") is not False or not inputs or any(d.disk for d in inputs.values()):
            return plan
        if (
            isinstance(tree, exp.Union)
            and len(inputs) == 2
            and all(d.row_span is None for d in inputs.values())
            and not any(tree.args.get(k) for k in ("order", "limit", "offset"))
            and cursor.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0]
        ):
            plan["append_boundary"] = inputs["left"].count
            return plan
        unique = not isinstance(tree, exp.Union) and unique_matching_keys(cursor, inputs)
        augmented, witnesses = set_occurrences(tree, inputs, columns, unique=unique)
        if _binds_columns(cursor, augmented, bindings, columns, len(columns) + len(witnesses)):
            return _plan(storage, columns, augmented, witnesses)
        return plan
    occurrence = winner_or_unpivot_query(tree, dependencies)
    if occurrence:
        augmented, witnesses = occurrence
        if _binds_columns(cursor, augmented, bindings, columns, len(columns) + len(witnesses)):
            return _plan(storage, columns, augmented, witnesses)
        return _plan(storage, columns, query)
    eligible = (
        isinstance(tree, exp.Select)
        and not any(tree.args.get(k) for k in ("distinct", "with_", "qualify"))
        and not tree.find(exp.Subquery, exp.Pivot)
        and not has_filtering_join(tree)
        and not is_volatile(tree)
    )
    if eligible:
        tables = list(tree.find_all(exp.Table))
        eligible = all(t.name in dependencies for t in tables)
    if eligible:
        schema = {name: {c["name"]: c["type"] for c in data.columns} for name, data in dependencies.items()}
        try:
            augmented = expand_group_by_all(qualify(tree.copy(), dialect="duckdb", schema=schema))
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
            keys = []
            if grouping and not has_grouping_sets(grouping):
                keys = [(expression, uid("__dp_group_")) for expression in grouping.expressions]
                groups = {sql(expression): hidden for expression, hidden in keys}
            elif not grouping and not outer_aggregates(augmented):
                witnesses = {
                    alias: {"column": uid("__dp_witness_"), "dataset": data.id}
                    for alias, data in aliases.items()
                }
            if witnesses or groups:
                # Rewrite original rowid columns before appending physical rowids.
                to_physical(augmented, dependencies)
                for expression, hidden in keys:
                    augmented.append("expressions", expression.copy().as_(hidden, quoted=True))
                for alias, witness in witnesses.items():
                    augmented.append(
                        "expressions", exp.column("rowid", table=alias).as_(witness["column"], quoted=True)
                    )
                instrumented = sql(augmented)
                if _binds_columns(cursor, instrumented, bindings, columns, len(augmented.expressions)):
                    query = instrumented
                else:
                    # Losing this node's lineage is better than publishing shifted columns.
                    witnesses, groups = {}, {}
        except (sqlglot.errors.SqlglotError, KeyError, IndexError):
            witnesses, groups = {}, {}
    return _plan(storage, columns, query, witnesses, groups)


def unique_matching_keys(cursor, inputs):
    """Prove that matching tuples cannot repeat on either side using one ordered integer key."""
    left, right = inputs["left"], inputs["right"]
    integers = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"}
    for a, b in zip(left.columns, right.columns, strict=True):
        if a["type"] == b["type"] and a["type"] in integers:
            break
    else:
        return False
    # Values outside the overlapping range cannot pair. A strictly increasing
    # sequence inside it proves uniqueness regardless of the scan order chosen.
    bounds, checks = [], []
    for side, data, column in (("l", left, a), ("r", right, b)):
        key, relation = qi(data.stored(column["name"])), qi(data.relation)
        bounds.append(
            f"(SELECT min({key}) lo, max({key}) hi, count(*) > count({key}) has_null FROM {relation}) {side}"
        )
        checks.append(
            f"NOT EXISTS (SELECT 1 FROM (SELECT {key} AS k, lag({key}) OVER () AS previous "
            f"FROM {relation} WHERE {key} BETWEEN (SELECT lo FROM bounds) AND (SELECT hi FROM bounds)) s "
            "WHERE k <= previous)"
        )
    query = (
        "WITH bounds AS (SELECT greatest(l.lo,r.lo) lo, least(l.hi,r.hi) hi, "
        f"l.has_null AND r.has_null shared_null FROM {bounds[0]} CROSS JOIN {bounds[1]}) "
        f"SELECT NOT shared_null AND {checks[0]} AND {checks[1]} FROM bounds"
    )
    return cursor.execute(query).fetchone()[0]


def set_occurrences(tree, inputs, columns, *, unique=False):
    """Pair occurrences in the query that produces the result, after DuckDB aligns the operands."""
    append = isinstance(tree, exp.Union)
    witnesses = {
        side: {"dataset": data.id, "column": uid("__dp_witness_")}
        for side, data in inputs.items()
        if side == "left" or not isinstance(tree, exp.Except)
    }
    marker, rid, occurrence = (qi(uid("__dp_")) for _ in range(3))
    branches = []
    for side, data in inputs.items():
        fields = [f"{qi(data.stored(c['name']))} AS {qi(c['name'])}" for c in data.columns]
        if append:
            fields.extend(
                f"{'rowid' if side == key else 'NULL::BIGINT'} AS {qi(w['column'])}"
                for key, w in witnesses.items()
            )
        else:
            fields.extend([f"rowid AS {rid}", f"{str(side == 'right').upper()} AS {marker}"])
        branches.append(f"SELECT {', '.join(fields)} FROM {qi(data.relation)}")
    union = " UNION ALL BY NAME " if tree.args.get("by_name") else " UNION ALL "
    aligned = union.join(branches)
    if append:
        # BY NAME appends right-only fields after the left witness columns.
        fields = [qi(c["name"]) for c in columns] + [qi(w["column"]) for w in witnesses.values()]
        query = f"SELECT {', '.join(fields)} FROM ({aligned}) u"
    else:
        names = [qi(c["name"]) for c in columns]
        keys = ", ".join(names)
        fields = [f"l.{n}" for n in names]
        fields += [
            f"{'l' if side == 'left' else 'r'}.{rid} AS {qi(w['column'])}" for side, w in witnesses.items()
        ]
        equal = " AND ".join(f"l.{n} IS NOT DISTINCT FROM r.{n}" for n in names)
        join = "ANTI JOIN" if isinstance(tree, exp.Except) else "JOIN"
        number = "" if unique else f", row_number() OVER (PARTITION BY {keys}) AS {occurrence}"
        if not unique:
            equal += f" AND l.{occurrence} = r.{occurrence}"
        query = (
            f"WITH aligned AS NOT MATERIALIZED ({aligned}) "
            f"SELECT {', '.join(fields)} FROM (SELECT *{number} FROM aligned WHERE NOT {marker}) l "
            f"{join} (SELECT *{number} FROM aligned WHERE {marker}) r ON {equal}"
        )
    if tree.args.get("order") and not append:
        query = f"SELECT * FROM ({query}) paired"
    for clause in ("order", "limit", "offset"):
        if tree.args.get(clause):
            query += " " + sql(tree.args[clause])
    return query, witnesses


def winner_or_unpivot_query(tree, dependencies):
    """Carry the source rowid through row selection or expansion alongside the public values."""
    if not isinstance(tree, exp.Select) or not tree.args.get("from_"):
        return None
    table = tree.args["from_"].this
    if not isinstance(table, exp.Table) or table.name not in dependencies:
        return None
    if tree.args.get("qualify") and dedup_window(tree) is not None:
        clause = sql(tree.args["qualify"])
    elif table.args.get("pivots") and (shape := reshape_input(tree)):
        pivot = shape[1]
        fields = pivot.args.get("fields") or []
        # A dynamic column list could consume a newly added witness.
        if (
            not pivot.args.get("unpivot")
            or len(fields) != 1
            or not fields[0].expressions
            or not all(simple_column(c) for c in fields[0].expressions)
            or any(tree.args.get(k) for k in ("order", "limit", "offset"))
        ):
            return None
        clause = sql(pivot)
    else:
        return None
    data = dependencies[table.name]
    hidden = uid("__dp_witness_")
    public = [f"{qi(data.stored(c['name']))} AS {qi(c['name'])}" for c in data.columns]
    source = f"(SELECT {', '.join(public)}, rowid AS {qi(hidden)} FROM {qi(data.relation)})"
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
        alias: {identifier_key(public): stored for public, stored in data.column_map.items()}
        for alias, data in aliases.items()
        if data.column_map
    }
    for column in tree.find_all(exp.Column):
        if stored := stored_names.get(column.table, {}).get(identifier_key(column.name)):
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
    tree = sqlglot.parse_one(query, read="duckdb")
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
