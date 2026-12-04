"""Retain the rows a recursive CTE carries from one iteration to the next.

DuckDB evaluates `WITH RECURSIVE` with a working table. UNION ALL forwards every
candidate. UNION forwards the tuples that no earlier iteration produced. USING KEY
applies each iteration's candidates to the key's row in the result: the last
candidate of a key wins. Under UNION, only a key that is new or whose row changes
is forwarded. Under UNION ALL every candidate is.

Each iteration is a stage whose rows keep their captured witnesses. Only the
dataset that the next iteration reads is retained in addition, and only when it
differs from the stored iteration. No survivor history or parent list is stored:
a UNION result row is its tuple's first occurrence, and a USING KEY result row is
the key's last forwarded row, found once after the last iteration.

The last candidate of a key follows DuckDB's working-table and key-table order,
which stored iterations cannot reproduce. Candidates of one key with different
rows therefore run natively. Equal candidates are interchangeable and all trace,
except under UNION ALL when several remain in the key's last iteration.
"""

from dataclasses import dataclass

from sqlglot import exp

from .materialize import identity_type
from .reshape import identifier_key
from .sql_subqueries import Unsupported
from .util import qi, uid


@dataclass(frozen=True)
class Mode:
    # "all": UNION ALL, "distinct": UNION, "key": USING KEY with UNION, "key_all": USING KEY with UNION ALL.
    kind: str
    keys: tuple[int, ...] = ()

    @property
    def dedup(self):
        return self.kind != "all"


def recursion_mode(cte, seed):
    distinct = cte.this.args.get("distinct") is not False
    keys = cte.args.get("key_expressions")
    if not keys:
        return Mode("distinct" if distinct else "all")
    names = cte.alias_column_names or seed.named_selects
    positions = {identifier_key(name): i for i, name in enumerate(names)}
    if (
        "*" in names
        or len(positions) != len(names)
        or any(not isinstance(k, exp.Identifier) or identifier_key(k.name) not in positions for k in keys)
    ):
        raise Unsupported
    return Mode("key" if distinct else "key_all", tuple(positions[identifier_key(k.name)] for k in keys))


def keeps_keys(term, reference, names, keys):
    """Whether each step row keeps the key of the one row it reads from the previous iteration."""
    source = term.args.get("from_") and term.args["from_"].this
    if (
        term.args.get("joins")
        or not isinstance(source, exp.Table)
        or identifier_key(source.name) != reference
        or source.args.get("pivots")
        or term.find(exp.Explode, exp.Unnest)
    ):
        return False
    alias = identifier_key(source.alias_or_name)

    def own(column, name):
        return (
            isinstance(column, exp.Column)
            and identifier_key(column.name) == identifier_key(name)
            and (not column.table or identifier_key(column.table) == alias)
        )

    if len(term.expressions) == 1 and isinstance(term.expressions[0], exp.Star):
        # REPLACE can rewrite a key; EXCLUDE and RENAME shift the column positions.
        return not any(term.expressions[0].args.values())
    return len(term.expressions) == len(names) and all(
        own(term.expressions[i].unalias(), names[i]) for i in keys
    )


def binary_text(cursor, tree, tables):
    """DuckDB's working table compares text by bytes. Refuse when a collation could merge tuples."""
    if tree.find(exp.Collate) or cursor.execute("SELECT current_setting('default_collation')").fetchone()[0]:
        raise Unsupported
    relations = [data.relation for data in tables.values()]
    collated = cursor.execute(
        "SELECT 1 FROM duckdb_tables() WHERE list_contains(?, table_name) AND sql ILIKE '%COLLATE%' LIMIT 1",
        [relations],
    ).fetchone()
    if collated:
        raise Unsupported


ORDERED_TYPES = (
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
    "TIMESTAMP",
    "BOOLEAN",
    "VARCHAR",
)


def orderable(kind):
    """Types whose ordering agrees with IS NOT DISTINCT FROM, with comparable Python values.

    Floating point is excluded: -0.0 equals 0.0 and NaN equals NaN.
    """
    return kind in ORDERED_TYPES or kind.startswith("DECIMAL(")


INTEGER_TYPES = (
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
)
# Largest key range that a bitmap of keys may cover: 2 MiB per bitmap.
BITMAP_SPAN = 1 << 24


@dataclass(frozen=True)
class Bitmap:
    """Integer keys in [low, high] as bits: building one hashes nothing."""

    kind: str
    low: int
    high: int

    def bits(self, field):
        return f"bitstring_agg({field}, {self.low}, {self.high})"

    def zero(self):
        return f"bitstring('0'::BIT, {self.high - self.low + 1})"

    def position(self, field):
        wide = {"HUGEINT": "HUGEINT", "UBIGINT": "HUGEINT", "UHUGEINT": "UHUGEINT"}.get(self.kind, "BIGINT")
        return f"({field}::{wide} - {self.low})::INTEGER"


def bitmap(kind, bounds):
    if kind not in INTEGER_TYPES or bounds is None or bounds[0] is None:
        return None
    low, high, _ = bounds
    return Bitmap(kind, low, high) if high - low < BITMAP_SPAN else None


def merge(ranges, summary):
    if ranges is None:
        return dict(summary)
    merged = {}
    for i, (low, high, nulls) in summary.items():
        if i not in ranges:
            continue
        previous_low, previous_high, previous_nulls = ranges[i]
        lows = [v for v in (low, previous_low) if v is not None]
        highs = [v for v in (high, previous_high) if v is not None]
        merged[i] = (min(lows, default=None), max(highs, default=None), nulls or previous_nulls)
    return merged


def disjoint(summary, ranges):
    """Whether some column proves that no candidate tuple equals an earlier one."""
    for i, (low, high, nulls) in summary.items():
        if ranges is None or i not in ranges:
            continue
        previous_low, previous_high, previous_nulls = ranges[i]
        if nulls and previous_nulls:
            continue
        if low is None or previous_low is None or high < previous_low or previous_high < low:
            return True
    return False


def fields(data, alias, positions=None):
    """Stored columns of a dataset, by position."""
    columns = data.columns if positions is None else [data.columns[i] for i in positions]
    return [f"{alias}.{qi(data.stored(c['name']))}" for c in columns]


def same(left, right):
    return " AND ".join(f"{a} IS NOT DISTINCT FROM {b}" for a, b in zip(left, right, strict=True)) or "TRUE"


class Survivors:
    """The datasets each iteration forwards, which the recursive result unites in order."""

    def __init__(self, cursor, mode, store, read, discard, *, unique_keys=False):
        self.cursor, self.mode = cursor, mode
        # The step keeps the keys of the row it reads, which the previous iteration forwards once each.
        self.unique_keys = unique_keys
        # Value ranges of every row forwarded so far, per orderable column.
        self.ranges = None
        self.store, self.read, self.discard = store, read, discard
        self.forwarded = []
        # Identity offset of the next forwarded dataset in the UNION ALL stage, as view_identity counts it.
        self.offset = 0
        # USING KEY with UNION: the current row of each key and its identity in the union.
        self.state = None
        self.temporary = []

    def exists(self, query):
        return self.cursor.execute(f"SELECT EXISTS ({query})").fetchone()[0]

    def unseen(self, plan):
        """UNION: the candidates of a tuple that no earlier iteration produced, in one pass."""
        if self.mode.kind != "distinct":
            return plan["query"]
        names = [f"n.{qi(c['name'])}" for c in plan["columns"]]
        seen = " UNION ALL ".join(
            f"SELECT {', '.join(f'{f} AS _dp_c{i}' for i, f in enumerate(fields(d, 'd')))} FROM {qi(d.relation)} d"
            for d in self.forwarded
        )
        previous = [f"s._dp_c{i}" for i in range(len(names))]
        return f"SELECT n.* FROM ({plan['query']}) n ANTI JOIN ({seen}) s ON {same(names, previous)}"

    def repeats(self, level):
        """UNION: whether the iteration produced a tuple twice."""
        tuple_ = ", ".join(fields(level, "l"))
        return self.exists(f"SELECT 1 FROM {qi(level.relation)} l GROUP BY {tuple_} HAVING count(*) > 1")

    def forward(self, level):
        """The dataset the next iteration reads, or None when the iteration forwards no row."""
        mode = self.mode
        forwarded = level
        if mode.kind == "distinct":
            if self.repeats(level):
                # Equal occurrences of one iteration are forwarded once and all trace to it.
                forwarded = self.store(self.read(level).distinct(), level.port + " distinct")
        elif mode.kind == "key_all":
            if self.repeated(level, self.summary(level, keys_only=True)):
                self.unambiguous(level)
        elif mode.kind == "key":
            summary = self.summary(level)
            repeated = (not self.forwarded or not self.unique_keys) and self.repeated(level, summary)
            if repeated:
                self.unambiguous(level)
            unchanged = self.unchanged(level, summary)
            if repeated or unchanged:
                forwarded = self.store(
                    self.read(level).distinct(),
                    level.port + " forwarded",
                    executed=self.changed(level, unchanged),
                )
                if not forwarded.count:
                    self.discard(forwarded)
                    return None
            if self.state:
                self.replace(forwarded)
            self.ranges = merge(self.ranges, summary)
        self.forwarded.append(forwarded)
        self.offset += forwarded.count if forwarded.row_span is None else forwarded.row_span
        return forwarded

    def key_bitmap(self, data, ranges):
        if len(self.mode.keys) != 1:
            return None
        (key,) = self.mode.keys
        return bitmap(data.columns[key]["type"], ranges.get(key))

    def repeated(self, level, summary):
        """Whether two candidates of the iteration share a key."""
        relation = qi(level.relation)
        keys = fields(level, "l", self.mode.keys)
        if keys_bitmap := self.key_bitmap(level, summary):
            # Distinct keys set distinct bits; NULL keys are one key.
            (key,) = keys
            return self.cursor.execute(
                f"SELECT coalesce(bit_count({keys_bitmap.bits(key)}), 0) + (count(*) > count({key}))::INTEGER "
                f"< count(*) FROM {relation} l"
            ).fetchone()[0]
        return self.exists(f"SELECT 1 FROM {relation} l GROUP BY {', '.join(keys)} HAVING count(*) > 1")

    def unambiguous(self, level):
        """Refuse candidates of one key with different rows.

        DuckDB keeps the last such candidate in the order of its working table and of
        its key table, which the stored iterations cannot reproduce.
        """
        values = ", ".join(f"{f} AS _dp_c{i}" for i, f in enumerate(fields(level, "l")))
        keys = ", ".join(f"_dp_c{i}" for i in self.mode.keys)
        rows = f"SELECT DISTINCT {values} FROM {qi(level.relation)} l"
        if self.exists(f"SELECT 1 FROM ({rows}) GROUP BY {keys} HAVING count(*) > 1"):
            raise Unsupported

    def summary(self, data, *, keys_only=False):
        """Per orderable column: minimum, maximum and whether a NULL occurs."""
        positions = [
            i
            for i, c in enumerate(data.columns)
            if orderable(c["type"]) and (not keys_only or i in self.mode.keys)
        ]
        if not positions:
            return {}
        stored = fields(data, "d")
        aggregates = ", ".join(
            f"min({stored[i]}), max({stored[i]}), count(*) > count({stored[i]})" for i in positions
        )
        record = self.cursor.execute(f"SELECT {aggregates} FROM {qi(data.relation)} d").fetchone()
        return {i: tuple(record[3 * n : 3 * n + 3]) for n, i in enumerate(positions)}

    def unchanged(self, level, summary):
        """Whether a candidate equals its key's current row: DuckDB then forwards nothing for it."""
        if not self.forwarded or disjoint(summary, self.ranges):
            # A column whose values never met an earlier row's cannot repeat one.
            return False
        relation = qi(level.relation)
        if self.state is None:
            previous = self.forwarded[-1]
            match = same(fields(level, "l"), fields(previous, "f"))
            if self.exists(f"SELECT 1 FROM {relation} l SEMI JOIN {qi(previous.relation)} f ON {match}"):
                return True
            keys = same(fields(level, "l", self.mode.keys), fields(previous, "f", self.mode.keys))
            if not self.exists(f"SELECT 1 FROM {relation} l ANTI JOIN {qi(previous.relation)} f ON {keys}"):
                # The previous iteration forwarded every candidate key: it holds their current rows.
                return False
            # Other keys have their current row further back.
            self.state = self.last_rows()
        match = same(fields(level, "l"), self.state_fields(level))
        return self.exists(f"SELECT 1 FROM {relation} l SEMI JOIN {qi(self.state)} s ON {match}")

    def narrow(self):
        """The forwarded rows by position, with their identity in the union of forwarded rows."""
        branches, offset = [], 0
        for data in self.forwarded:
            values = ", ".join(f"{f} AS _dp_c{i}" for i, f in enumerate(fields(data, "f")))
            branches.append(
                f"SELECT {values}, f.rowid::BIGINT + {offset} AS _dp_union, {len(branches)} AS _dp_level "
                f"FROM {qi(data.relation)} f"
            )
            offset += data.count if data.row_span is None else data.row_span
        return " UNION ALL ".join(branches)

    def last_rows(self):
        """A table of each key's last forwarded row, with its identity in the union of forwarded rows."""
        state = uid("recursive_state_")
        self.temporary.append(state)
        # USING KEY with UNION forwards one row per key per iteration.
        keys_bitmap = self.mode.kind == "key" and self.key_bitmap(self.forwarded[0], self.ranges or {})
        if keys_bitmap:
            query = self.walk(keys_bitmap)
        else:
            width = len(self.forwarded[0].columns)
            keys = ", ".join(f"_dp_c{i}" for i in self.mode.keys)
            values = ", ".join(
                f"_dp_c{i}" if i in self.mode.keys else f"arg_max_null(_dp_c{i}, _dp_union) AS _dp_c{i}"
                for i in range(width)
            )
            # The levels of the two last forwarded rows of each key.
            levels = ", max_by(_dp_level, _dp_union, 2) AS _dp_levels" if self.mode.kind == "key_all" else ""
            query = f"SELECT {values}, max(_dp_union) AS _dp_union{levels} FROM ({self.narrow()}) u GROUP BY {keys}"
        self.cursor.execute(f"CREATE TABLE {qi(state)} AS {query}")
        if self.mode.kind == "key_all" and self.exists(
            f"SELECT 1 FROM {qi(state)} WHERE len(_dp_levels) = 2 AND _dp_levels[1] = _dp_levels[2]"
        ):
            # UNION ALL forwards every equal candidate of a key, and the result row keeps one
            # identity: it could not list the other candidates of the key's last iteration.
            raise Unsupported
        return state

    def walk(self, keys_bitmap):
        """Visit forwarded datasets from the last, keeping the rows of keys no later dataset forwarded.

        Keys are bits of a bitmap, so no hash table of the forwarded rows is built.
        """
        offsets, offset = [], 0
        for data in self.forwarded:
            offsets.append(offset)
            offset += data.count if data.row_span is None else data.row_span
        covered, fresh = uid("recursive_keys_"), uid("recursive_fresh_")
        self.temporary.extend((covered, fresh))
        (key,) = self.mode.keys
        branches, null_kept = [], False
        for index in reversed(range(len(self.forwarded))):
            data = self.forwarded[index]
            relation = qi(data.relation)
            (field,) = fields(data, "f", [key])
            bits = (
                f"SELECT coalesce({keys_bitmap.bits(field)}, {keys_bitmap.zero()}) AS b, "
                f"count(*) > count({field}) AS nulls FROM {relation} f"
            )
            values = ", ".join(f"{f} AS _dp_c{i}" for i, f in enumerate(fields(data, "f")))
            select = f"SELECT {values}, f.rowid::BIGINT + {offsets[index]} AS _dp_union FROM {relation} f"
            if not branches:
                self.cursor.execute(f"CREATE TABLE {qi(covered)} AS {bits}")
                (null_kept,) = self.cursor.execute(f"SELECT nulls FROM {qi(covered)}").fetchone()
                branches.append(select)
                continue
            self.cursor.execute(
                f"CREATE OR REPLACE TABLE {qi(fresh)} AS SELECT x.b & ~c.b AS b, c.b | x.b AS covered, x.nulls "
                f"FROM {qi(covered)} c, ({bits}) x"
            )
            count, nulls = self.cursor.execute(f"SELECT bit_count(b), nulls FROM {qi(fresh)}").fetchone()
            # NULL keys are one key, whose last row is the survivor.
            null = nulls and not null_kept
            null_kept = null_kept or nulls
            conditions = [f"{field} IS NULL"] if null else []
            if count:
                kept = uid("recursive_fresh_")
                self.temporary.append(kept)
                self.cursor.execute(f"CREATE TABLE {qi(kept)} AS SELECT b FROM {qi(fresh)}")
                self.cursor.execute(
                    f"CREATE OR REPLACE TABLE {qi(covered)} AS SELECT covered AS b FROM {qi(fresh)}"
                )
                select += f", {qi(kept)} k"
                conditions.append(f"get_bit(k.b, {keys_bitmap.position(field)}) = 1")
            if conditions:
                branches.append(f"{select} WHERE {' OR '.join(conditions)}")
        return " UNION ALL ".join(branches)

    def state_fields(self, data, positions=None):
        indexes = range(len(data.columns)) if positions is None else positions
        return [f"s._dp_c{i}" for i in indexes]

    def changed(self, level, unchanged):
        """USING KEY with UNION: the last candidate of each key, unless it equals the key's row."""

        def executed(plan):
            relation = qi(level.relation)
            projected = ", ".join(
                f"{field} AS {qi(c['name'])}"
                for field, c in zip(fields(level, "l"), plan["columns"], strict=True)
            )
            keys = ", ".join(fields(level, "l", self.mode.keys))
            last = f"SELECT max(l.rowid) FROM {relation} l GROUP BY {keys}"
            # Candidates of one key are equal: any of them is the last.
            query = f"SELECT {projected} FROM {relation} l WHERE l.rowid IN ({last})"
            if not unchanged:
                return query
            names = [f"f.{qi(c['name'])}" for c in plan["columns"]]
            return f"SELECT f.* FROM ({query}) f ANTI JOIN {qi(self.state)} s ON {same(names, self.state_fields(level))}"

        if unchanged and self.state is None:
            self.state = self.last_rows()
        return executed

    def replace(self, forwarded):
        """Apply forwarded rows to the current row of each key, with their union identities."""
        values = ", ".join(f"{f} AS _dp_c{i}" for i, f in enumerate(fields(forwarded, "f")))
        keys = same(self.state_fields(forwarded, self.mode.keys), fields(forwarded, "f", self.mode.keys))
        state = uid("recursive_state_")
        self.cursor.execute(
            f"CREATE TABLE {qi(state)} AS SELECT s.* FROM {qi(self.state)} s ANTI JOIN {qi(forwarded.relation)} f "
            f"ON {keys} UNION ALL SELECT {values}, f.rowid::BIGINT + {self.offset} AS _dp_union "
            f"FROM {qi(forwarded.relation)} f"
        )
        self.temporary.append(state)
        self.cursor.execute(f"DROP TABLE {qi(self.state)}")
        self.temporary.remove(self.state)
        self.state = state

    def result(self, union, label):
        """The recursive CTE: the union of forwarded rows, or each key's last forwarded row."""
        if not self.mode.keys:
            return union
        if len(self.forwarded) > 1 and union.row_span is None:
            # The forwarded identities assume the union is a view over its operands.
            raise Unsupported
        alias = uid("_dp_union_")
        query = exp.select(*(exp.column(c["name"], table=alias, quoted=True) for c in union.columns)).from_(
            exp.alias_(exp.to_table(union.table), alias, table=True, quoted=True)
        )
        kind = identity_type(self.cursor, union)

        def executed(plan):
            if len(plan["witnesses"]) != 1:
                raise Unsupported
            ((source, witness),) = plan["witnesses"].items()
            if source != alias or witness["dataset"] != union.id or witness["column"] == "rowid":
                raise Unsupported
            names = [qi(c["name"]) for c in plan["columns"]]
            if self.state is None:
                self.state = self.last_rows()
            values = [f"s._dp_c{i}" for i in range(len(names))]
            identity, relation = "s._dp_union", f"{qi(self.state)} s"
            projected = ", ".join(f"{v} AS {n}" for v, n in zip(values, names, strict=True))
            return (
                f"SELECT {projected}, CAST({identity} AS {kind}) AS {qi(witness['column'])} FROM {relation}"
            )

        return self.store(query, label, materialized=True, executed=executed)

    def close(self):
        for table in self.temporary:
            self.cursor.execute(f"DROP TABLE IF EXISTS {qi(table)}")
        self.temporary.clear()
