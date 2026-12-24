"""What agents read in the catalog: finding, describing and querying published datasets.

The assistant and external agents call these through the tools of `assistant/catalog.py`, which bound
their answers. Every call checks again what the account may read; a dataset it may not read is never
told apart from one that does not exist.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, TypeVar

from .catalog_sql import Answer, SealedQueries, Source, UnknownRelation
from .data_catalog import fold_text
from .execution.results import NUMERIC_TYPES, TEMPORAL_TYPES
from .published_copies import TABLE, MissingCopy, projection
from .semantics import MAX_SQL_LENGTH
from .types import Record
from .util import Problem, clean, qi

if TYPE_CHECKING:
    from .engine import Engine

SETTING = "agent_sql"
SQL_OFF = (
    "SQL written by agents is turned off on this Duckpad instance (Instance settings → AI assistant). "
    "query_catalog still computes the measures of a dataset, and describe_dataset lists them; for other "
    "questions, ask a person who can open the project."
)
AGENT_SQL = (
    "An agent wrote this SQL: no person checked that it computes what the question means. Say so when "
    "you give the result, with the datasets below and the date of their last update."
)
# Verified questions that a search result shows, among those that hold searched words.
MATCHING_QUESTIONS = 3
# Names of readable datasets that an error suggests.
MAX_SUGGESTED = 20
K = TypeVar("K")
T = TypeVar("T")
IDENTIFIER = re.compile(r"[a-z0-9_]+")
WORD = re.compile(r"[^\W_]+")


@dataclass
class Hit:
    """A dataset or a table that a search found, and the columns that hold searched words."""

    # `dataset`, `table` or `file`.
    type: str
    # The published dataset, or its connection.
    record: Record
    schema: str = ""
    name: str = ""
    columns: list[str] = field(default_factory=list)
    # The measures of a dataset that hold some, and all its definitions.
    measures: list[str] = field(default_factory=list)
    meaning: Record = field(default_factory=dict)
    # Its verified questions that hold some, as agents get them.
    questions: list[Record] = field(default_factory=list)
    # Distinct words found, then where: a name or a description counts more than a column.
    rank: tuple[int, int] = (0, 0)


def word_pattern(word: str) -> re.Pattern[str]:
    """Where a searched word counts in folded text: short words alone, others inside longer ones."""
    if word.isascii() and len(word) <= 2:
        return re.compile(rf"(?<![^\W_]){word}(?![^\W_])")
    if word.isascii() and len(word) <= 3:
        return re.compile(rf"(?<![^\W_]){word}")
    # "regions" also finds "region".
    return re.compile(re.escape(word[:-1] if len(word) >= 5 and word.endswith("s") else word))


def ranked(
    words: list[re.Pattern[str]], header: str, columns: Iterable[tuple[K, str]]
) -> tuple[tuple[int, int], list[K]]:
    """How well folded texts answer a search, and the columns that hold at least one of its words."""
    inside = {index for index, word in enumerate(words) if word.search(header)}
    found, matched = set(inside), []
    for name, text in columns:
        if hits := {index for index, word in enumerate(words) if word.search(text)}:
            found |= hits
            matched.append((len(hits), name))
    # Sorting is stable: columns that hold as many words keep their order.
    matched.sort(key=lambda item: -item[0])
    return (len(found), 2 * len(inside) + len(found - inside)), [name for _, name in matched]


class AgentCatalog:
    def __init__(self, engine: Engine) -> None:
        self.engine, self.datasets = engine, engine.published_datasets
        self.queries = SealedQueries(engine.store.paths.published / ".queries", isolated=engine.isolated)

    # The instance switch

    def settings(self) -> Record:
        return {"enabled": True, **self.engine.store.get("settings", SETTING, {})}

    def configure(self, enabled: bool) -> Record:
        """Let agents write SQL on published datasets, or stop them from the next query on."""
        self.engine.store.put("settings", SETTING, {"enabled": enabled})
        return self.settings()

    # Finding

    def find(self, user: Record, query: str) -> list[Hit]:
        """Datasets, then tables of connections, that hold words of a search; all without words.

        Those that hold the most words come first, so that a whole question finds something.
        """
        words = [word_pattern(word) for word in dict.fromkeys(WORD.findall(fold_text(query)))]
        hits = []
        readable = self.engine.semantics.readable(user)
        checked = self.engine.store.verified_answers()
        for record in readable.values():
            meaning = self.datasets.definitions(record)
            others, measures = self.engine.semantics.words(record, meaning["semantics"])
            header = fold_text(f"{record['id']} {record['name']} {meaning['description']} {others}")
            columns = [
                (c["name"], fold_text(f"{c['name']} {meaning['columns'].get(c['name'], '')}"))
                for c in self.datasets.columns(record)
            ]
            entries = [("measure", name, fold_text(text)) for name, text in measures]
            entries += [("column", name, text) for name, text in columns]
            questions = self.examples(
                self.engine.questions.presented(user, record, meaning["semantics"], readable, checked)
            )
            entries += [("question", q["question"], fold_text(q["question"])) for q in questions]
            rank, matched = ranked(words, header, [((kind, name), text) for kind, name, text in entries])
            found = {
                k: [name for kind, name in matched if kind == k] for k in ("measure", "column", "question")
            }
            asked = {question["question"]: question for question in questions}
            hits.append(
                Hit(
                    "dataset",
                    record,
                    name=record["name"],
                    columns=found["column"],
                    measures=found["measure"],
                    meaning=meaning,
                    questions=[asked[text] for text in found["question"]],
                    rank=rank,
                )
            )
        for connection, entries in self.engine.data_catalog.searchable(user):
            for entry in entries:
                rank, matched = ranked(words, entry.resource_folded, entry.columns)
                hits.append(Hit(entry.kind, connection, entry.schema, entry.name, matched, rank=rank))
        if words:
            hits = [hit for hit in hits if hit.rank[0]]
        return sorted(
            hits,
            key=lambda h: (
                -h.rank[0],
                h.type != "dataset",
                -h.rank[1],
                h.schema.casefold(),
                h.name.casefold(),
            ),
        )

    def presented(self, hit: Hit, columns: int) -> Record:
        """A search result, with at most some of its matching columns."""
        if hit.type != "dataset":
            description, known = self.engine.data_catalog.described(
                hit.record["id"], hit.type, hit.schema, hit.name
            )
            result: Record = {
                "type": hit.type,
                "connection": hit.record["name"],
                **({"schema": hit.schema} if hit.schema else {}),
                "name": hit.name,
                "description": description,
            }
        else:
            meaning = hit.meaning
            known = [
                {**c, "description": meaning["columns"].get(c["name"], "")}
                for c in self.datasets.columns(hit.record)
            ]
            result = {
                "type": "dataset",
                "dataset": hit.record["id"],
                "name": hit.name,
                "description": meaning["description"],
                "updated": (hit.record["data"] or {}).get("updated"),
                "matching_measures": [
                    {key: measure[key] for key in ("name", "formula", "description")}
                    for measure in self.engine.semantics.measures(hit.record, meaning["semantics"])
                    if measure["name"] in hit.measures[:columns]
                ],
            }
            if hit.questions:
                result["verified_questions"] = hit.questions[:MATCHING_QUESTIONS]
        by_name = {column["name"]: column for column in known}
        result["matching_columns"] = [
            {key: by_name[name][key] for key in ("name", "type", "description")}
            for name in hit.columns[:columns]
            if name in by_name
        ]
        return result

    def examples(self, questions: list[Record]) -> list[Record]:
        """The verified questions that nothing puts in doubt, each with the call that answers it."""
        sql = self.settings()["enabled"]
        return [
            {
                "question": question["question"],
                "query": question["query"]
                if "sql" in question["query"]
                else {"dataset": question["dataset"], **question["query"]},
                "verified": question["verified"],
            }
            for question in questions
            if question["offered"] and (sql or "sql" not in question["query"])
        ]

    # Describing

    def describe(self, user: Record, identity: str) -> Record:
        """All that an agent needs before it queries a dataset, with every readable column."""
        record = self.datasets.get(user, identity.strip())
        view = self.datasets.view(user, record)
        data = view["data"]
        result: Record = {
            "dataset": record["id"],
            "name": view["name"],
            "description": view["description"],
            "waiting": data is None,
            **{key: view[key] for key in ("measures", "relationships", "grain", "synonyms", "notes")},
            "default_date": view["date"] or None,
            "verified_questions": self.examples(view["questions"]),
            "columns": [{key: c[key] for key in ("name", "type", "description")} for c in view["columns"]],
        }
        if data is None:
            result["note"] = "This dataset has no data yet: it waits for the next run."
        else:
            result |= {
                "row_count": data["count"],
                "environment": (view["environment"] or {}).get("name", view["environment_name"]),
                "launch_values": data["launch_values"],
                **self.origin(user, record),
                "tests": data["tests"],
            }
        if view["project"]:
            # For its members, who can follow a figure up to its sources with the project tools.
            result["project"] = {
                "name": view["project"]["name"],
                "worktree": view["project"]["worktree"],
                "node": view["node"],
                "port": view["port"],
            }
        return result

    def origin(self, user: Record, record: Record) -> Record:
        """Where the data of a copy comes from, as every answer cites it."""
        data, failed = record["data"], record["failure"]
        tests = self.datasets.tests(user, record)
        failing = [test["name"] for test in tests if test["status"] != "ok"]
        return {
            "updated": data["updated"],
            "last_update_failed": failed["at"] if failed else None,
            "run": data["run"],
            "version": {key: data[key] for key in ("commit", "branch", "tag") if data[key]},
            "tests": {
                "state": "warning" if failing else "passed" if tests else "none",
                "passed": len(tests) - len(failing),
                "warnings": failing[:10],
            },
        }

    # Reading values

    def values(self, user: Record, identity: str, name: str, search: str, limit: int) -> Record:
        """The distinct values of a column, the most frequent first."""
        identity = identity.strip()

        def read(record: Record, data: Record, columns: list[Record]) -> Record:
            column = next((c for c in columns if c["name"] == name), None)
            if column is None:
                close = [c["name"] for c in columns if c["name"].casefold() == name.casefold()]
                names = close or [c["name"] for c in columns[:MAX_SUGGESTED]]
                more = "…" if not close and len(columns) > len(names) else ""
                raise Problem(
                    f"{identity} has no column {name[:200]}. Columns: {', '.join(names)}{more}",
                    422,
                    {"code": "unknown_column"},
                )
            value = qi(data["stored"].get(name, name))
            ordered = NUMERIC_TYPES.fullmatch(column["type"]) or TEMPORAL_TYPES.fullmatch(column["type"])
            bounds = f"min({value}), max({value})" if ordered else "NULL, NULL"
            condition, bindings = "", {}
            if text := search.strip():
                folded = "strip_accents(lower({}))"
                condition = f"WHERE contains({folded.format(f'CAST({value} AS VARCHAR)')}, {folded.format('$search')})"
                bindings = {"search": text}
            with self.datasets.copies.reading(record["project"], data["id"]) as (cursor, relation):
                summary = cursor.execute(
                    f"SELECT count(*), count(*) - count({value}), count(DISTINCT {value}), {bounds} FROM {relation}"
                ).fetchone()
                assert summary is not None
                rows = cursor.execute(
                    f"SELECT {value} AS value, count(*) AS rows FROM {relation} {condition} GROUP BY 1 "
                    f"ORDER BY 2 DESC, CAST(value AS VARCHAR) LIMIT {int(limit) + 1}",
                    bindings,
                ).fetchall()
            count, nulls, distinct, low, high = clean(summary)
            return {
                "dataset": record["id"],
                "column": name,
                "type": column["type"],
                "row_count": count,
                "null_count": nulls,
                "distinct_count": distinct,
                **({"min": low, "max": high} if ordered else {}),
                "values": [{"value": value, "rows": rows} for value, rows in clean(rows[:limit])],
                "truncated": len(rows) > limit,
                "updated": data["updated"],
            }

        result = self.datasets.read(user, identity, read)
        self._still_readable(user, {identity: {name}})
        return result

    # Querying

    def query(self, user: Record, sql: str, limit: int) -> Record:
        """The first rows of the SELECT of an agent, and the origin of the datasets it reads."""
        if not self.settings()["enabled"]:
            raise Problem(SQL_OFF, 403, {"code": "agent_sql_off"})
        return {**self.select(user, sql, limit), "notice": AGENT_SQL}

    def select(self, user: Record, sql: str, limit: int) -> Record:
        """The first rows of one SELECT on the datasets an account may read, and their origin."""
        if not sql.strip():
            raise Problem("Pass one SELECT query in sql", 422)
        if len(sql) > MAX_SQL_LENGTH:
            raise Problem(f"The SQL is longer than {MAX_SQL_LENGTH:,} characters", 422)
        readable = partial(self.engine.semantics.readable, user)
        _, answer, read = self.answer(readable, limit, lambda _: sql, lambda sql: sql)
        self._still_readable(
            user, {name: {c["name"] for c in self.datasets.columns(record)} for name, record in read.items()}
        )
        return {
            **self._result(user, answer, read, limit),
            "sql": sql,
            "sql_author": "agent",
        }

    def measure(self, user: Record, dataset: str, asked: Record, limit: int) -> Record:
        """The first rows of declared measures by group. No agent wrote their SQL."""
        prepared, answer, read = self.answer(
            partial(self.engine.semantics.readable, user),
            limit,
            lambda readable: self.engine.semantics.prepare(user, readable, dataset, asked),
            lambda prepared: prepared.sql,
        )
        self._still_readable(user, prepared.read)
        result = self._result(user, answer, read, limit)
        if not result["rows"] or (not asked["group_by"] and all(v is None for v in result["rows"][0])):
            result["note"] = (
                "No row matches, or those that do hold no value for these measures. Compute a count of rows "
                "to tell, and read the values of a filtered column with column_values."
            )
        return {
            **result,
            "dataset": prepared.dataset,
            "measures": prepared.measures,
            "relationships": prepared.relationships,
            **({"period": prepared.period} if prepared.period else {}),
            "sql": prepared.sql,
            "sql_author": "duckpad",
        }

    def answer(
        self,
        datasets: Callable[[], dict[str, Record]],
        limit: int,
        prepare: Callable[[dict[str, Record]], T],
        query: Callable[[T], str],
    ) -> tuple[T, Answer, dict[str, Record]]:
        """What a query was prepared as, its first rows and those of the `datasets` that it read."""
        for _ in range(3):
            readable = datasets()
            try:
                prepared = prepare(readable)
                sql = query(prepared)
                # Identifiers only hold these characters: a query cannot name another dataset.
                named = [name for name in dict.fromkeys(IDENTIFIER.findall(sql.lower())) if name in readable]
                opened = {name: readable[name] for name in named if self.datasets.columns(readable[name])}
                answer = self.run(sql, opened, limit + 1)
            except MissingCopy:
                # A run replaced a copy since: read its new one.
                continue
            except UnknownRelation as error:
                raise self.unknown(str(error), readable) from None
            return prepared, answer, {name: opened[name] for name in answer.datasets}
        raise Problem(
            "The copy of a dataset is missing. The next run restores it.",
            409,
            {"code": "published_copy_missing"},
        )

    def _result(self, user: Record, answer: Answer, read: dict[str, Record], limit: int) -> Record:
        return {
            "columns": [{"name": name, "type": type_name} for name, type_name in answer.columns],
            "rows": clean(answer.rows[:limit]),
            # One more row was read, to tell whether there are others.
            "truncated": len(answer.rows) > limit,
            "datasets": [
                {"dataset": name, "name": record["name"], **self.origin(user, record)}
                for name, record in read.items()
            ],
        }

    def run(self, sql: str, opened: Mapping[str, Record], limit: int) -> Answer:
        """The first `limit` rows of a query on the copies of some datasets, in a sealed worker."""
        copies = [(record["project"], record["data"]["id"]) for record in opened.values()]
        with self.datasets.copies.holding(copies) as paths:
            sources = [
                Source(
                    name,
                    record["data"]["id"],
                    path,
                    projection(self.datasets.columns(record), record["data"]["stored"], renamed=True),
                    TABLE,
                )
                for (name, record), path in zip(opened.items(), paths, strict=True)
            ]
            return self.queries.run(sql, sources, limit)

    @staticmethod
    def unknown(name: str, readable: Mapping[str, Record]) -> Problem:
        if name.lower() in readable:
            return Problem(
                f"The dataset {name.lower()} has no data yet: it waits for the next run",
                409,
                {"code": "published_dataset_waiting"},
            )
        names = sorted(readable)
        known = ", ".join(names[:MAX_SUGGESTED]) + ("…" if len(names) > MAX_SUGGESTED else "")
        return Problem(
            f"Unknown dataset: {name[:200]}. "
            + (
                f"Datasets you can query: {known}"
                if names
                else "No published dataset is open to this account."
            ),
            422,
            {"code": "unknown_dataset"},
        )

    def _still_readable(self, user: Record, read: dict[str, set[str]]) -> None:
        """Refuse an answer whose dataset was closed, or whose column was excluded, while it was read."""
        for identity, columns in read.items():
            record = self.datasets.get(user, identity)
            if not columns <= {column["name"] for column in self.datasets.columns(record)}:
                raise Problem(f"The dataset {identity} changed while it was read. Try again.", 409)
