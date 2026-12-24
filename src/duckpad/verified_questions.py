"""Verified questions: business questions whose answer someone checked, tried again at each update.

The question, its query, its author and its date are definitions, saved in semantics.json. Its
answer holds data: it stays in the database of this instance and never reaches Git. After an update
of a dataset, one background thread runs the queries of its questions again, without any model, and
compares their answers with those that were verified when the period they cover is over.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from . import measures, semantics
from .bundle import bundle_to_files
from .catalog_sql import UnknownRelation, check
from .reshape import identifier_key
from .semantic_suggestions import canonical
from .types import Record
from .util import Problem, clean, digest, error_detail, failure, now

if TYPE_CHECKING:
    from .engine import Engine

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
# Two sums of the same floating-point numbers differ by their last digits.
TOLERANCE = 1e-9
# Characters of the rows of an answer that this instance keeps.
MAX_ANSWER = 1_000_000
# Seconds before a check tries again: the queries of the catalog were too many, or too slow.
RETRY = 5.0
# Why the measures of a question no longer are those someone verified, as project checks tell it.
MEASURE_DOUBTS = {
    "measure_changed": "uses the measure {}, whose formula changed since someone verified it",
    "measure_missing": "uses the measure {}, which is no longer defined",
}


def normalized(query: Record) -> Record:
    """A query in one shape, so that two spellings of the same one have the same answer."""
    limit = {"limit": query["limit"]} if query.get("limit", DEFAULT_LIMIT) != DEFAULT_LIMIT else {}
    if "sql" in query:
        return {"sql": query["sql"].strip(), **limit}
    period = {key: value for key, value in (query.get("period") or {}).items() if value}
    optional = {"group_by": query.get("group_by"), "filters": query.get("filters"), "period": period}
    return {
        "measures": query["measures"],
        **{key: value for key, value in optional.items() if value},
        **({"order": [list(item) for item in query["order"]]} if query.get("order") else {}),
        **limit,
    }


def asked(query: Record) -> Record:
    """A query with every argument that computing measures reads."""
    empty: Record = {"measures": [], "group_by": [], "filters": [], "period": None, "order": []}
    return {**empty, **{key: value for key, value in query.items() if key in empty}}


def measure_doubt(question: Record, entry: Record) -> tuple[str, str]:
    """Why a question no longer computes what someone verified, and its measure; empty otherwise."""
    formulas = {identifier_key(m["name"]): m["formula"] for m in entry.get("measures", [])}
    verified = {identifier_key(name): text for name, text in question.get("formulas", {}).items()}
    for name in question["query"].get("measures", []):
        key = identifier_key(name.strip())
        if key not in formulas:
            return "measure_missing", name
        before, formula = verified.get(key, formulas[key]), formulas[key]
        # Reading a formula costs more than all the rest: most are written as they were.
        if before != formula and canonical(before) != canonical(formula):
            return "measure_changed", name
    return "", ""


@lru_cache(maxsize=1024)
def _serialized(sql: str) -> str:
    row = measures._cursor().execute("SELECT json_serialize_sql($1)", [sql]).fetchone()
    assert row is not None
    return str(row[0])


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right or math.isclose(left, right, rel_tol=TOLERANCE)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_same, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


def _order(row: list[Any]) -> str:
    return json.dumps([f"{value:.6g}" if isinstance(value, float) else value for value in row], default=str)


def same_answer(left: Record, right: Record) -> bool:
    """Whether two answers hold the same rows, whatever the order of those that a query leaves free."""
    if left["columns"] != right["columns"] or left["truncated"] != right["truncated"]:
        return False
    first, second = left["rows"], right["rows"]
    return _same(first, second) or _same(sorted(first, key=_order), sorted(second, key=_order))


def kept(answer: Record) -> Record:
    """What this instance keeps of an answer, or a Problem when it is too long to be verified."""
    result = {
        "columns": [column["name"] for column in answer["columns"]],
        "rows": answer["rows"],
        "truncated": answer["truncated"],
    }
    if len(json.dumps(result["rows"], default=str)) > MAX_ANSWER:
        raise Problem(
            "This answer is too long to be verified. Group more, or select fewer columns.",
            422,
            {"code": "question_answer_large"},
        )
    return result


class VerifiedQuestions:
    def __init__(self, engine: Engine) -> None:
        self.engine, self.store = engine, engine.store
        self.datasets, self.catalog = engine.published_datasets, engine.agent_catalog
        self.changed = threading.Condition()
        # Datasets whose questions wait for the thread, which only lives while there are some.
        self.waiting: dict[str, None] = {}
        self.thread: threading.Thread | None = None
        self.closing = False

    # What accounts get

    def presented(
        self,
        user: Record,
        record: Record,
        entry: Record,
        readable: Mapping[str, Record] | None = None,
        checked: Mapping[str, Mapping[str, Record]] | None = None,
        *,
        effective: bool = True,
    ) -> list[Record]:
        """The verified questions of a dataset, with what their last check found.

        Accounts outside the project only get those that nothing puts in doubt, without their
        author. `effective` definitions are those of the data: their answers follow it.
        """
        questions = entry.get("questions", [])
        if not questions:
            return []
        member = self.datasets.role(user, record["project"]) is not None
        readable = self.engine.semantics.readable(user) if readable is None else readable
        states = (
            self.store.verified_answers(record["id"]) if checked is None else checked.get(record["id"], {})
        )
        result, outdated = [], False
        for question in questions:
            query = normalized(question["query"])
            found = self._state(
                question, query, record, entry, readable, states.get(digest(query)), effective
            )
            outdated |= found.pop("outdated")
            if not member:
                if not found["offered"]:
                    continue
                found |= {"error": None, "error_detail": None}
            result.append(
                {
                    "question": question["question"],
                    "dataset": record["id"],
                    "query": query,
                    "author": question.get("author", "") if member else "",
                    "verified": question.get("verified", ""),
                    "closed": question.get("closed", False),
                    **found,
                }
            )
        if outdated and effective:
            # Definitions that changed without a new copy, or an instance that stopped before its checks.
            self.replay([record["id"]])
        return result

    def _state(
        self,
        question: Record,
        query: Record,
        record: Record,
        entry: Record,
        readable: Mapping[str, Record],
        last: Record | None,
        effective: bool,
    ) -> Record:
        """Whether a question still has its answer, and whether agents get it as an example."""

        def state(name: str, *, offered: bool = False, outdated: bool = False, **more: Any) -> Record:
            empty = {"measure": "", "error": None, "error_detail": None}
            return {"state": name, "offered": offered, "outdated": outdated, **empty, **more}

        try:
            names = self._names(query, record["id"], entry, readable)
        except UnknownRelation:
            # The same words whether it is closed to this account or does not exist.
            return state("dataset")
        doubt, measure = measure_doubt(question, entry)
        if doubt:
            return state(doubt, measure=measure)
        if last is None:
            return state("waiting", outdated=record["data"] is not None)
        if not last["read"].keys() <= readable.keys():
            return state("dataset")
        if last["status"] == "failed":
            found = state("failed", error=last["error"], error_detail=last["error_detail"])
        elif not question.get("closed"):
            found = state("runs", offered=True)
        elif last["same"] is None:
            # Verified on another instance: this one has nothing to compare with.
            found = state("new", offered=True)
        else:
            found = state("same" if last["same"] else "changed", offered=last["same"])
        if effective and last["signature"] != self._signature(query, entry, names, readable):
            # Its answer is that of the previous data, until the thread gets to it.
            return {**found, "state": "waiting", "outdated": True}
        return found

    def _names(self, query: Record, dataset: str, entry: Record, known: Mapping[str, Record]) -> list[str]:
        """The datasets that a query reads, or UnknownRelation for one that is not `known`."""
        if "sql" in query:
            try:
                return check(_serialized(query["sql"]), known)
            except Problem:
                # Refused before it reads anything.
                return []
        labels = [*query.get("group_by", []), *(item["column"] for item in query.get("filters", []))]
        labels.append((query.get("period") or {}).get("column", ""))
        used = {identifier_key(label.strip().partition(".")[0]) for label in labels if "." in label}
        targets = [r["dataset"] for r in entry.get("relationships", []) if identifier_key(r["name"]) in used]
        for name in targets:
            if name not in known:
                raise UnknownRelation(name)
        return list(dict.fromkeys([dataset, *targets]))

    @staticmethod
    def _signature(query: Record, entry: Record, names: list[str], known: Mapping[str, Record]) -> str:
        """What an answer depends on: the copies it reads, and the definitions its query names."""
        used = {identifier_key(name.strip()) for name in query.get("measures", [])}
        return digest(
            [
                query,
                {name: (known[name]["data"] or {}).get("id") for name in names if name in known},
                [m["formula"] for m in entry.get("measures", []) if identifier_key(m["name"]) in used],
                [] if "sql" in query else [entry.get("relationships", []), entry.get("date", "")],
            ]
        )

    def question(self, user: Record, record: Record, text: str) -> tuple[Record, Record]:
        """A verified question that an account gets, and the definitions of its dataset."""
        entry = self.datasets.definitions(record)["semantics"]
        key = semantics.question_key(text)
        for question in self.presented(user, record, entry):
            if semantics.question_key(question["question"]) == key:
                return question, entry
        raise Problem("Verified question not found", 404, {"code": "question_not_found"})

    # Answering

    def compute(self, user: Record, dataset: str, query: Record) -> Record:
        """The answer of a query on the current copies, with the rights of an account."""
        limit = query.get("limit", DEFAULT_LIMIT)
        if "sql" in query:
            return self.catalog.select(user, query["sql"], limit)
        return self.catalog.measure(user, dataset, asked(query), limit)

    def answer(self, user: Record, dataset: str, text: str) -> Record:
        """A verified question and its answer now, with the verified one for the members of the project.

        A reference tells who verified it, and values that the data may no longer hold.
        """
        record = self.datasets.get(user, dataset)
        question, _ = self.question(user, record, text)
        query = question["query"]
        result: Record = {
            "question": question,
            "answer": {"query": query, "dataset": dataset, **self.compute(user, dataset, query)},
            "reference": None,
        }
        if question["closed"] and self.datasets.role(user, record["project"]) is not None:
            key = digest(query)
            last = self.store.verified_answers(dataset).get(key)
            reference = self.store.verified_reference(dataset, key)
            readable = self.engine.semantics.readable(user)
            if reference and last and last["read"].keys() <= readable.keys():
                result["reference"] = reference
                result["same"] = same_answer(reference, kept(result["answer"]))
        return result

    # Verifying

    def verify(self, user: Record, dataset: str, data: Any) -> Record:
        """Save a question whose answer an editor has just checked, or accept its new answer.

        The query runs again: what someone verifies is what the instance computes, never what a
        browser sends. An answer that is no longer the one they saw is shown to them first.
        """
        record = self.datasets.get(user, dataset, "editor")
        if record["data"] is None:
            raise Problem(
                "This dataset has no data yet: it waits for the next run",
                409,
                {"code": "published_dataset_waiting"},
            )
        text = " ".join(data.question.split())
        query = normalized(data.query.model_dump(exclude_none=True, exclude_unset=True))
        question: Record = {
            "question": text,
            "query": query,
            "author": user["username"],
            "verified": now()[:10],
            **({"closed": True} if data.closed else {}),
        }
        # Refuses what the file would refuse, before anything is computed.
        semantics.declarations({"semantics": {"output:result": {"questions": [question]}}})
        entry = self.datasets.definitions(record)["semantics"]
        answer: Record = {"query": query, "dataset": dataset, **self.compute(user, dataset, query)}
        read = {source["dataset"] for source in answer["datasets"]}
        if dataset not in read:
            raise Problem(
                f"This answer does not read {record['name']}: save it with the dataset it reads",
                422,
                {"code": "question_other_dataset", "dataset": record["name"]},
            )
        reference = kept(answer)
        shown = {"columns": data.answer.columns, "rows": data.answer.rows, "truncated": data.answer.truncated}
        if not same_answer(reference, shown):
            raise Problem(
                "The data changed since this answer. Check the new one, then save it.",
                409,
                {"code": "question_answer_changed", "answer": answer},
            )
        if formulas := {m["name"]: m["formula"] for m in answer.get("measures", [])}:
            question["formulas"] = formulas
        self._write(record, question, data.replaces)
        self._check(dataset, entry, query, {**reference, "by": user["username"], "at": now()})
        view = self.datasets.view(user, self.datasets.get(user, dataset))
        # Definitions of a newer version of the project wait for the data it computes.
        waits = all(
            semantics.question_key(q["question"]) != semantics.question_key(text) for q in view["questions"]
        )
        return {"dataset": view, "waits": waits}

    def _write(self, record: Record, question: Record, replaces: str | None) -> None:
        """Save a question with the definitions of its output, on the main branch of its project."""
        projects = self.engine.projects
        main = self.store.get("project", record["project"])["main"]
        with projects.locked(main):
            current = projects.snapshot(main)
            bundle = current["bundle"]
            if bundle is None:
                raise Problem("Project files are invalid", 422, current["diagnostics"])
            semantics.declarations(bundle)
            if self.datasets.source(bundle, record) is None:
                raise Problem(
                    "This output no longer exists on the main branch",
                    409,
                    {"code": "published_output_missing"},
                )
            key, entry = semantics.defined(bundle, record["node"], record["port"])
            questions = list(entry.get("questions", []))
            keys = [semantics.question_key(item["question"]) for item in questions]
            own = semantics.question_key(question["question"])
            replaced = (
                keys.index(old) if replaces and (old := semantics.question_key(replaces)) in keys else None
            )
            if own in keys and keys.index(own) != replaced:
                raise Problem(
                    "This question is already verified. Open it to accept its new answer.",
                    409,
                    {"code": "question_exists"},
                )
            if replaced is None:
                questions.append(question)
            else:
                # Fields of a later release stay as they are.
                known = {k: v for k, v in questions[replaced].items() if k not in semantics.QUESTION_FIELDS}
                questions[replaced] = {**known, **question}
            document = bundle.get("semantics") or {}
            bundle["semantics"] = {**document, key: {**entry, "questions": questions}}
            # The repository stays locked meanwhile: no dependency is resolved for a question.
            projects.write(main, current["revision"], bundle_to_files(bundle), relock=False)

    # Checking again

    def replay(self, datasets: Iterable[str]) -> None:
        """Check the questions of datasets in the background, and those of others that read them."""
        with self.changed:
            names = dict.fromkeys(datasets)
            if self.closing or not names:
                return
            self.waiting |= names
            if self.thread is None:
                self.thread = threading.Thread(target=self._work, name="verified-questions", daemon=True)
                self.thread.start()

    def close(self) -> None:
        with self.changed:
            self.closing = True
            thread = self.thread
            self.changed.notify_all()
        self.catalog.queries.close()
        if thread is not None:
            thread.join()

    def _work(self) -> None:
        while True:
            with self.changed:
                if self.closing or not self.waiting:
                    self.thread = None
                    return
                updated, self.waiting = self.waiting, {}
            try:
                # Those that answer from an updated dataset through a relationship or a join.
                others = [
                    dataset
                    for dataset, states in self.store.verified_answers().items()
                    if any(updated.keys() & state["read"].keys() for state in states.values())
                ]
                for dataset in dict.fromkeys([*updated, *others]):
                    self._replay(dataset)
            except Exception:
                if not self.closing:
                    logger.exception("Cannot check the verified questions of %s", ", ".join(updated))

    def _replay(self, dataset: str) -> None:
        record = self.store.get("published_dataset", dataset)
        if record is None or record["data"] is None:
            return
        entry = self.datasets.definitions(record)["semantics"]
        queries = {digest(query): query for query in self._queries(entry)}
        states = self.store.verified_answers(dataset)
        for key, query in queries.items():
            if self.closing:
                return
            self._check(dataset, entry, query, last=states.get(key))
        project = self.store.get("project", record["project"])
        main = self.engine.projects.snapshot(project["main"], committed=True)["bundle"]
        if unknown := states.keys() - queries.keys():
            # The main branch can hold questions that wait for the data it computes.
            _, latest = semantics.defined(main, record["node"], record["port"])
            if main is not None:
                unknown -= {digest(query) for query in self._queries(latest)}
            self.store.delete_verified_answers(dataset, unknown)

    @staticmethod
    def _queries(entry: Record) -> list[Record]:
        return [normalized(question["query"]) for question in entry.get("questions", [])]

    def _check(
        self,
        dataset: str,
        entry: Record,
        query: Record,
        verified: Record | None = None,
        *,
        last: Record | None = None,
    ) -> None:
        """Answer a query with the current copies, and keep what this says of its reference.

        `verified` is a new reference. Nothing is computed while the `last` check still holds.
        """
        key, late = digest(query), False
        while not self.closing:
            known = {record["id"]: record for record in self.store.published_datasets()}
            try:
                names = self._names(query, dataset, entry, known)
            except UnknownRelation:
                return
            if dataset not in known:
                return
            signature = self._signature(query, entry, names, known)
            if verified is None and last is not None and last["signature"] == signature:
                return
            # An error can only name the datasets that the question reads.
            datasets = {name: known[name] for name in dict.fromkeys([dataset, *names])}
            try:
                answer, read = self._computed(datasets, dataset, query)
                error = None
            except Problem as problem:
                # A busy server can stop a query that usually answers: it gets a second chance.
                slow = not late and (error_detail(problem) or {}).get("code") == "query_timeout"
                late |= slow
                if slow or problem.status == 429:
                    with self.changed:
                        self.changed.wait_for(lambda: self.closing, RETRY)
                    continue
                answer, read, error = None, {name: [] for name in datasets}, problem
            if self.closing:
                return
            if self._keep(dataset, key, signature, datasets, answer, read, error, verified):
                return

    def _computed(
        self, datasets: Mapping[str, Record], dataset: str, query: Record
    ) -> tuple[Record, dict[str, list[str]]]:
        """The answer of a query for Duckpad itself, and the columns it reads."""
        limit = query.get("limit", DEFAULT_LIMIT)
        prepare: Callable[[Any], Any]
        if "sql" in query:
            prepare, text = lambda _: None, lambda _: query["sql"]
        else:
            prepare = lambda known: self.engine.semantics.prepare(None, known, dataset, asked(query))  # noqa: E731
            text = lambda prepared: prepared.sql  # noqa: E731
        prepared, answer, read = self.catalog.answer(lambda: dict(datasets), limit, prepare, text)
        columns = (
            {name: sorted(names) for name, names in prepared.read.items()}
            if prepared
            else {name: [c["name"] for c in self.datasets.columns(record)] for name, record in read.items()}
        )
        result = {
            "columns": [{"name": name} for name, _ in answer.columns],
            "rows": clean(answer.rows[:limit]),
            "truncated": len(answer.rows) > limit,
        }
        return kept(result), columns

    def _keep(
        self,
        dataset: str,
        key: str,
        signature: str,
        datasets: Mapping[str, Record],
        answer: Record | None,
        read: dict[str, list[str]],
        error: Problem | None,
        verified: Record | None,
    ) -> bool:
        """Record a check, unless a copy changed while it ran: False asks for another one."""
        with self.store.transaction():
            for name, record in datasets.items():
                current = self.store.get("published_dataset", name)
                if current is None:
                    return name == dataset
                same = (current["data"] or {}).get("id") == (record["data"] or {}).get("id")
                if not same or not set(read.get(name, [])) <= set(current["shown"]):
                    return False
            if verified is None:
                reference = self.store.verified_reference(dataset, key)
                before = self.store.verified_answers(dataset).get(key)
                if reference and before:
                    # A reference keeps reading what it read when someone verified it.
                    read = {
                        name: sorted({*read.get(name, []), *before["read"].get(name, [])})
                        for name in read.keys() | before["read"].keys()
                    }
            else:
                reference = verified
            state = {
                "status": "failed" if error else "answered",
                "same": same_answer(reference, answer) if reference and answer else None,
                **failure(str(error) if error else "", error_detail(error) if error else None),
                "signature": signature,
                "at": now(),
            }
            self.store.put_verified_answer(dataset, key, state=state, read=read, reference=reference)
        return True

    def forget(self, dataset: str, shown: set[str] | None = None) -> None:
        """Delete the answers that read a dataset, or one of its columns that is not `shown`."""
        with self.store.transaction():
            for owner, states in self.store.verified_answers().items():
                gone = [
                    key
                    for key, state in states.items()
                    if dataset in state["read"]
                    and (shown is None or not set(state["read"][dataset]) <= shown)
                ]
                if gone:
                    self.store.delete_verified_answers(owner, gone)
