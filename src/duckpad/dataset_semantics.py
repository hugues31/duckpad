"""The semantics of published datasets: what readers get, what editors check, and measure queries.

`semantics.py` holds the definitions as written in a project. Here they meet the columns that a
dataset shows and the other datasets an account may read. A definition that uses anything else is
left out for readers, and explained only to the members of the project.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import measures, semantics
from .column_documentation import described_columns
from .components import in_subtree
from .graph import reachable
from .measures import Field, Join, Relation, Request
from .node_names import node_name_parts
from .project_schema import documentation
from .published_copies import MissingCopy
from .reshape import identifier_key
from .semantic_suggestions import Flow, Target, computed_alike, grain_key, joined_alike, suggest
from .types import Record
from .util import Problem, clean, digest, qi
from .verified_questions import MEASURE_DOUBTS, measure_doubt

if TYPE_CHECKING:
    from .agent_catalog import AgentCatalog
    from .engine import Engine

# Names that an error lists.
MAX_LISTED = 20
MAX_MEASURES = 50


@dataclass(frozen=True)
class Computation:
    """What a measure query computes, as its answer explains it."""

    sql: str
    dataset: str
    measures: list[Record]
    relationships: list[Record]
    # The days it keeps, with the column that dates them.
    period: Record | None
    # The columns read from each dataset, checked again once the rows are read.
    read: dict[str, set[str]]


def listed(names: Iterable[str]) -> str:
    known = list(names)
    return ", ".join(known[:MAX_LISTED]) + ("…" if len(known) > MAX_LISTED else "")


def day(text: str | None, name: str) -> datetime.date | None:
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise Problem(f"period.{name} is a date such as 2026-07-01, not {text[:50]!r}", 422) from None


def problem_key(problem: Record) -> tuple[str, str, str]:
    return problem["kind"], problem["name"], problem["column"]


class DatasetSemantics:
    def __init__(self, engine: Engine, catalog: AgentCatalog) -> None:
        self.engine, self.datasets, self.catalog = engine, engine.published_datasets, catalog

    # What an account gets

    def types(self, record: Record) -> dict[str, str]:
        return {column["name"]: column["type"] for column in self.datasets.columns(record)}

    # `entry` holds the definitions as written, in the version that `PublishedDatasets.definitions` reads.

    def presented(
        self,
        user: Record | None,
        record: Record,
        entry: Record,
        readable: Mapping[str, Record] | None = None,
    ) -> Record:
        """The definitions an account can use: they only name columns and datasets it can read."""
        types = self.types(record)
        if readable is None:
            readable = self.readable(user) if user and entry.get("relationships") else {}
        relationships = []
        for relationship in entry.get("relationships", []):
            target = readable.get(relationship["dataset"])
            if target is None or not relationship["columns"].keys() <= types.keys():
                continue
            if set(relationship["columns"].values()) <= self.types(target).keys():
                relationships.append(
                    {
                        "name": relationship["name"],
                        "dataset": target["id"],
                        "dataset_name": target["name"],
                        "columns": relationship["columns"],
                    }
                )
        return {
            "measures": self.measures(record, entry),
            "relationships": relationships,
            "grain": entry["grain"] if entry.get("grain") and set(entry["grain"]) <= types.keys() else [],
            "date": entry["date"] if entry.get("date") in types else "",
            "synonyms": entry.get("synonyms", []),
            "notes": entry.get("notes", ""),
        }

    def measures(self, record: Record, entry: Record) -> list[Record]:
        """The measures that the columns of the copy can compute."""
        types, result = self.types(record), []
        for measure in entry.get("measures", []):
            try:
                measures.columns_read(measure["formula"], types)
            except Problem:
                continue
            result.append(
                {
                    "name": measure["name"],
                    "formula": measure["formula"],
                    "description": measure.get("description", ""),
                    "format": measure.get("format", "number"),
                    "synonyms": measure.get("synonyms", []),
                }
            )
        return result

    def words(self, record: Record, entry: Record) -> tuple[str, list[tuple[str, str]]]:
        """What a search reads: the other names and notes of a dataset, then the texts of each measure."""
        return " ".join([*entry.get("synonyms", []), entry.get("notes", "")]), [
            (measure["name"], " ".join([measure["name"], measure["description"], *measure["synonyms"]]))
            for measure in self.measures(record, entry)
        ]

    def readable(self, user: Record) -> dict[str, Record]:
        return {record["id"]: record for record, _ in self.datasets.readable(user)}

    # Joining without repeating a row

    def _repeated(self, record: Record, columns: list[str]) -> int:
        """How many keys of a dataset several of its rows share. A copy never changes: it is read once."""
        key = digest(["repeated", record["data"]["id"], sorted(columns)])

        def compute() -> int:
            names = ", ".join(map(measures.identifier, columns))
            present = " AND ".join(f"{measures.identifier(name)} IS NOT NULL" for name in columns)
            answer = self.catalog.run(
                f"SELECT count(*) FROM (SELECT {names} FROM {measures.identifier(record['id'])} "
                f"WHERE {present} GROUP BY {names} HAVING count(*) > 1)",
                {record["id"]: record},
                1,
            )
            return int(answer.rows[0][0])

        return self.datasets.cached(key, compute)

    def _join(self, record: Record, relationship: Record, target: Record) -> Join:
        """A relationship that a query can follow, or a Problem telling why it cannot."""
        own, other = self.types(record), self.types(target)
        for left, right in relationship["columns"].items():
            for name, types, dataset in ((left, own, record), (right, other, target)):
                if name not in types:
                    raise Problem(
                        f"{dataset['name']} has no column {name}",
                        422,
                        {"code": "relationship_unknown_column", "dataset": dataset["name"], "column": name},
                    )
            if not measures.comparable(own[left], other[right]):
                raise Problem(
                    f"{left} is {own[left]} and {target['name']} · {right} is {other[right]}: converting them "
                    "could match a row with several others. Give both columns the same type in the flow.",
                    422,
                    {
                        "code": "relationship_types",
                        "column": left,
                        "type": own[left],
                        "other": right,
                        "other_type": other[right],
                    },
                )
        columns = list(relationship["columns"].values())
        if repeated := self._repeated(target, columns):
            raise Problem(
                f"{target['name']} has several rows for {repeated:,} values of {', '.join(columns)}: following "
                "this relationship would count rows of this dataset several times. Point to a dataset that "
                "has one row per value.",
                422,
                {
                    "code": "relationship_repeats_rows",
                    "dataset": target["name"],
                    "columns": columns,
                    "count": repeated,
                },
            )
        return Join(relationship["name"], Relation(target["id"], other), relationship["columns"])

    # Computing measures

    def prepare(
        self, user: Record | None, readable: Mapping[str, Record], identity: str, asked: Record
    ) -> Computation:
        """The query that computes measures of a dataset, or a Problem telling what to correct.

        Without a `user`, Duckpad asks for the members of the project.
        """
        identity = identity.strip()
        if identity not in readable:
            raise self.catalog.unknown(identity, readable)
        record = readable[identity]
        if record["data"] is None:
            raise self.catalog.unknown(identity, readable)
        base = Relation(identity, self.types(record))
        entry = self.datasets.definitions(record)["semantics"]
        known = self.presented(user, record, entry, readable)
        chosen = self._chosen(user, record, entry, known, asked["measures"])
        joins: dict[str, Join] = {}

        def column(label: str) -> Field:
            return self._field(record, base, known, readable, joins, label)

        groups = []
        for label in asked["group_by"]:
            text, _, period = label.rpartition(":")
            if period not in measures.PERIODS or label in base.types:
                text, period = label, ""
            group = column(text)
            if period and not measures.temporal(group.type):
                raise Problem(f"{text} is {group.type}: only a date can be grouped by {period}", 422)
            groups.append((group, period or None))
        filters = [self._filter(item, column, known["measures"]) for item in asked["filters"]]
        request = Request(
            base,
            [(measure["name"], measure["formula"]) for measure in chosen],
            groups,
            filters,
            self._period(asked["period"], identity, known, base, column),
            joins=joins,
        )
        names = [measures.group_label(group, period) for group, period in groups]
        labels = {identifier_key(name): name for name in [*names, *(measure["name"] for measure in chosen)]}
        for name, direction in asked["order"]:
            if (key := identifier_key(name.strip())) not in labels:
                raise Problem(
                    'Order by a list of [name, "asc" or "desc"] among the measures and groups of the query: '
                    + listed(sorted(labels.values())),
                    422,
                )
            request.order.append((labels[key], direction))
        read = {identity: {name for m in chosen for name in measures.columns_read(m["formula"], base.types)}}
        fields = [group for group, _ in groups] + [item[0] for item in filters]
        fields += [request.period[0]] if request.period else []
        for name, join in joins.items():
            read[identity] |= join.columns.keys()
            read.setdefault(join.target.dataset, set()).update(
                join.columns.values(), (item.column for item in fields if item.join == name)
            )
        read[identity] |= {item.column for item in fields if item.join is None}
        return Computation(
            measures.measure_query(request),
            identity,
            [{key: m[key] for key in ("name", "formula", "description", "format")} for m in chosen],
            [item for item in known["relationships"] if item["name"] in joins],
            {"column": request.period[0].label, **{k: v for k, v in asked["period"].items() if k != "column"}}
            if request.period
            else None,
            read,
        )

    def _chosen(
        self, user: Record | None, record: Record, entry: Record, known: Record, names: list[str]
    ) -> list[Record]:
        by_name = {identifier_key(measure["name"]): measure for measure in known["measures"]}
        if not names:
            raise Problem(
                f"Name the measures to compute. {self._offer(record, by_name)}",
                422,
                {"code": "unknown_measure"},
            )
        if len(names) > MAX_MEASURES:
            raise Problem(f"Compute at most {MAX_MEASURES} measures at once", 422)
        chosen: dict[str, Record] = {}
        for name in names:
            key = identifier_key(name.strip())
            if key in by_name:
                chosen[key] = by_name[key]
                continue
            if user is None or self.datasets.role(user, record["project"]) is not None:
                # A member learns why a measure of their project is not computed.
                for measure in entry.get("measures", []):
                    if identifier_key(measure["name"]) == key:
                        project_columns = [c["name"] for c in record["data"]["available"]]
                        measures.columns_read(measure["formula"], self.types(record), project_columns)
            raise Problem(
                f"{record['id']} has no measure {name[:200]}. {self._offer(record, by_name)}",
                422,
                {"code": "unknown_measure"},
            )
        return list(chosen.values())

    @staticmethod
    def _offer(record: Record, by_name: Mapping[str, Record]) -> str:
        if not by_name:
            return f"{record['id']} has no measure yet: write a SELECT in sql instead."
        return f"Measures of {record['id']}: {listed(m['name'] for m in by_name.values())}"

    def _field(
        self,
        record: Record,
        base: Relation,
        known: Record,
        readable: Mapping[str, Record],
        joins: dict[str, Join],
        label: str,
    ) -> Field:
        """The column that a request names: `region`, or `customers.segment` through a relationship."""
        text = label.strip()
        own = {identifier_key(name): name for name in base.types}
        if (key := identifier_key(text)) in own:
            return Field(own[key], own[key], base.types[own[key]])
        relationships = {identifier_key(item["name"]): item for item in known["relationships"]}
        name, dot, column = text.partition(".")
        found = relationships.get(identifier_key(name)) if dot else None
        if found is None:
            through = [f"{item['name']}.<column of {item['dataset']}>" for item in known["relationships"]]
            raise Problem(
                f"{base.dataset} has no column {text[:200]}. Columns: {listed(base.types)}"
                + (f". Through its relationships: {listed(through)}" if through else ""),
                422,
                {"code": "unknown_column"},
            )
        target = readable[found["dataset"]]
        types = self.types(target)
        columns = {identifier_key(other): other for other in types}
        if (key := identifier_key(column)) not in columns:
            raise Problem(
                f"{found['dataset']} has no column {column[:200]}. Columns: {listed(types)}",
                422,
                {"code": "unknown_column"},
            )
        if found["name"] not in joins:
            joins[found["name"]] = self._join(record, found, target)
        return Field(f"{found['name']}.{columns[key]}", columns[key], types[columns[key]], found["name"])

    @staticmethod
    def _filter(item: Record, column: Any, declared: list[Record]) -> tuple[Field, str, Any]:
        if identifier_key(item["column"].strip()) in {identifier_key(m["name"]) for m in declared}:
            try:
                field = column(item["column"])
            except Problem:
                raise Problem(
                    f"{item['column']} is a measure: filters choose rows before they are summed up. Order by "
                    "the measure instead, or write a SELECT with HAVING in sql.",
                    422,
                ) from None
        else:
            field = column(item["column"])
        operator = item.get("op", "=")
        # Refuses a wrong value here, with the name of its column.
        measures.condition("", field, operator, item.get("value"))
        return field, operator, item.get("value")

    @staticmethod
    def _period(
        asked: Record | None, identity: str, known: Record, base: Relation, column: Any
    ) -> tuple[Field, datetime.date | None, datetime.date | None] | None:
        if not asked:
            return None
        start, end = day(asked.get("start"), "start"), day(asked.get("end"), "end")
        if start is None and end is None:
            raise Problem("A period has a start, an end, or both", 422)
        if start and end and start > end:
            raise Problem("A period starts before it ends", 422)
        label = asked.get("column") or known["date"]
        if not label:
            dates = [name for name, type_name in base.types.items() if measures.temporal(type_name)]
            raise Problem(
                f"{identity} has no default date: name one in period.column"
                + (f", such as {listed(dates)}" if dates else ""),
                422,
            )
        found = column(label)
        if not measures.temporal(found.type):
            raise Problem(f"{found.label} is {found.type}: a period needs a date", 422)
        return found, start, end

    # What editors write

    def columns(self, worktree: str, snapshot: Record, record: Record) -> tuple[list[Record], Record]:
        """The columns of an output in a version, and those that readers do not get, by reason."""
        source = self.datasets.source(snapshot["bundle"], record)
        columns = self.datasets.known_columns(worktree, snapshot, source, None) if source else []
        hidden, shown = set(record["hidden"]), set(record["shown"])
        return (
            [column for column in columns if column["name"] not in hidden],
            {
                "excluded": [column["name"] for column in columns if column["name"] in hidden],
                "new": [column["name"] for column in columns if column["name"] not in hidden | shown],
            },
        )

    def record_of(self, worktree: str, node: str, port: str) -> Record:
        """The published dataset of an output, seen from any branch of its project."""
        project = self.engine.projects.get(worktree)["project"]
        for record in self.engine.store.published_datasets(project):
            if (record["node"], record["port"]) == (node, port):
                return record
        raise Problem("Published dataset not found", 404, {"code": "published_dataset_not_found"})

    def editor(self, user: Record, worktree: str, node: str, port: str) -> Record:
        """What the Semantics tab shows besides the definitions, which are in the project files."""
        record = self.record_of(worktree, node, port)
        snapshot = self.engine.projects.snapshot(worktree)
        bundle = snapshot["bundle"]
        if bundle is None:
            raise Problem("Project files are invalid", 422, snapshot["diagnostics"])
        columns, others = self.columns(worktree, snapshot, record)
        _, entry = semantics.defined(bundle, node, port)
        found = self._suggestions(user, worktree, snapshot, record, columns, entry)
        # What the last update of the data told, whatever the version that this branch shows.
        questions = self.engine.questions.presented(user, record, entry, effective=False)
        return {
            "dataset": {
                "id": record["id"],
                "name": record["name"],
                "updated": (record["data"] or {}).get("updated"),
            },
            # Readers get what the main branch says: other branches change it once merged.
            "main": worktree == self.engine.store.get("project", record["project"])["main"],
            "columns": columns,
            "waiting": self._waiting(entry, columns, others["new"]),
            "problems": self._problems(user, record, entry, columns, others),
            "questions": [{k: q[k] for k in ("question", "state", "measure")} for q in questions],
            **found,
        }

    def proposed(self, user: Record, project: Record, record: Record | None, node: str, port: str) -> Record:
        """The measures of an output for the Publish dialog: declared ones, and what its flow suggests."""
        snapshot = self.engine.projects.snapshot(project["main"], committed=True)
        output = record or {"id": "", "project": project["id"], "node": node, "port": port, "data": None}
        source = self.datasets.source(snapshot["bundle"], output)
        if source is None:
            return {"measures": 0, "suggested": 0, "nodes": []}
        columns = self.datasets.known_columns(project["main"], snapshot, source, None)
        _, entry = semantics.defined(snapshot["bundle"], node, port)
        found = self._suggestions(user, project["main"], snapshot, output, columns, entry)
        nodes = {
            item["node"]: item["node_name"] for item in found["suggestions"]["measures"] if "node" in item
        }
        return {
            "measures": len(entry.get("measures", [])),
            "suggested": len(found["suggestions"]["measures"]),
            "nodes": [{"node": key, "name": name} for key, name in nodes.items()],
        }

    def _suggestions(
        self,
        user: Record,
        worktree: str,
        snapshot: Record,
        record: Record,
        columns: list[Record],
        entry: Record,
    ) -> Record:
        """What the flow suggests for an output, and where it computes what is declared."""
        bundle = snapshot["bundle"]
        source = self.datasets.source(bundle, record)
        empty: Record = {
            "suggestions": {"measures": [], "relationships": [], "grain": None},
            "computed": [],
            "joined": {},
            "tested": None,
        }
        if source is None or not columns:
            return empty
        # The environment of the catalog, or another one whose results tell the columns of the sources.
        ran = [context.environment for context in self.engine.pool.all(worktree)]
        for environment in dict.fromkeys([self.datasets.environment(), *ran]):
            try:
                outputs, steps, _ = self.engine.column_lineage.analysis(
                    worktree, environment, snapshot=snapshot
                )
            except Problem:
                continue
            if outputs.get(source, {}).get("columns"):
                break
        else:
            return empty
        shown = set(record.get("shown") or (column["name"] for column in columns))
        types = {c["name"]: c["type"] for c in columns if c["name"] in shown and c["type"]}
        targets = [
            Target(other["id"], other["name"], found, frozenset(other["shown"]))
            for other in self.engine.store.published_datasets(record["project"])
            if other["id"] != record["id"]
            and self.datasets.visible(user, other)
            and (found := self.datasets.source(bundle, other))
        ]
        flow = Flow(outputs, steps, source, types)
        descriptions = described_columns(self.engine, worktree, environment, snapshot)

        def describe(node: str, port: str, column: str) -> str:
            text: str = descriptions.get(f"{node}:{port}", {}).get(column, {}).get("description", "")
            return text

        found = suggest(flow, entry, targets, describe)

        def named(item: Record) -> Record:
            return {**item, "node_name": node_name_parts(bundle, item["node"])} if "node" in item else item

        project = self.engine.store.get("project", record["project"])
        tested = self.datasets.evidence(project, source)["key"]
        grain = None
        if (
            tested
            and not entry.get("grain")
            and set(tested["columns"]) <= types.keys()
            and (key := grain_key(tested["columns"])) not in entry.get("dismissed", [])
        ):
            grain = {"key": key, **tested}
        return {
            "suggestions": {
                "measures": [named(item) for item in found.measures],
                "relationships": [named(item) for item in found.relationships],
                "grain": grain,
            },
            "computed": [named(item) for item in computed_alike(flow, entry, targets)],
            "joined": {
                name: {"node": node, "node_name": node_name_parts(bundle, node)}
                for name, node in joined_alike(flow, entry, targets).items()
            },
            "tested": tested,
        }

    @staticmethod
    def _waiting(entry: Record, columns: list[Record], new: list[str]) -> dict[str, list[str]]:
        """The measures that readers get once someone shows the new columns they read."""
        names, result = [column["name"] for column in columns], {}
        for measure in entry.get("measures", []) if new else []:
            try:
                read = measures.columns_read(measure["formula"], names)
            except Problem:
                continue
            if hidden := [name for name in read if name in new]:
                result[measure["name"]] = hidden
        return result

    def _problems(
        self, user: Record, record: Record, entry: Record, columns: list[Record], others: Record
    ) -> list[Record]:
        """Definitions that name something which is not there, for the project's members."""
        result = [
            {
                "kind": "question",
                "name": question["question"],
                "column": None,
                "measure": measure,
                "reason": reason,
                "text": MEASURE_DOUBTS[reason].format(measure),
            }
            for question in entry.get("questions", [])
            for reason, measure in [measure_doubt(question, entry)]
            if reason
        ]
        if not columns:
            # The output is not known yet: nothing tells that a column is gone.
            return result
        names = [column["name"] for column in columns]
        excluded = others["excluded"]

        def missing(kind: str, name: str, column: str) -> None:
            reason = "excluded" if column in excluded else "missing"
            text = (
                f"uses the column {column}, which the catalog does not show"
                if reason == "excluded"
                else f"uses the column {column}, which the output no longer has"
            )
            result.append({"kind": kind, "name": name, "column": column, "reason": reason, "text": text})

        for measure in entry.get("measures", []):
            try:
                measures.columns_read(measure["formula"], names, excluded)
            except Problem as error:
                detail = error.detail if isinstance(error.detail, dict) else {}
                if detail.get("code") in ("formula_unknown_column", "formula_excluded_column"):
                    missing("measure", measure["name"], detail["column"])
                else:
                    result.append(
                        {
                            "kind": "measure",
                            "name": measure["name"],
                            "column": None,
                            "reason": "formula",
                            "text": f"has a formula that cannot be computed: {error}",
                        }
                    )
        readable = self.readable(user) if entry.get("relationships") else {}
        for relationship in entry.get("relationships", []):
            for column in relationship["columns"]:
                if column not in names:
                    missing("relationship", relationship["name"], column)
            target = readable.get(relationship["dataset"])
            if target is None:
                # The same words whether it is closed to this account or does not exist.
                result.append(
                    {
                        "kind": "relationship",
                        "name": relationship["name"],
                        "column": None,
                        "reason": "dataset",
                        "text": f"points to {relationship['dataset']}, which you cannot read or which is not published",
                    }
                )
                continue
            result += [
                {
                    "kind": "relationship",
                    "name": relationship["name"],
                    "column": column,
                    "reason": "target",
                    "text": f"uses the column {column}, which {target['name']} does not show",
                }
                for column in relationship["columns"].values()
                if target["data"] and column not in self.types(target)
            ]
        for column in entry.get("grain", []):
            if column not in names:
                missing("grain", "", column)
        if entry.get("date") and entry["date"] not in names:
            missing("date", "", entry["date"])
        return result

    def warnings(self, user: Record, snapshot: Record) -> list[Record]:
        """The problems of a project's definitions, among those of its files."""
        if not semantics.readable(snapshot["bundle"]):
            return []
        worktree = snapshot["worktree"]["id"]
        outputs = []
        for context in self.engine.pool.all(worktree):
            with context.lock:
                outputs += [
                    [context.environment, node, port, dataset.id, dataset.status]
                    for node, ports in context.outputs.items()
                    for port, dataset in ports.items()
                ]
        # Editors ask for the project every second: only a change computes this again.
        key = digest(
            [
                "warnings",
                worktree,
                snapshot["revision"],
                sorted(outputs),
                self.engine.store.configuration_revision,
                [
                    [record["id"], record["revision"], (record["data"] or {}).get("id"), project is not None]
                    for record, project in self.datasets.readable(user)
                ],
            ]
        )
        return self.datasets.cached(key, lambda: self._warnings(user, worktree, snapshot))

    def _warnings(self, user: Record, worktree: str, snapshot: Record) -> list[Record]:
        bundle, result = snapshot["bundle"], []
        for record in self.engine.store.published_datasets(snapshot["worktree"]["project"]):
            key, entry = semantics.defined(bundle, record["node"], record["port"])
            if not entry:
                continue
            columns, others = self.columns(worktree, snapshot, record)
            labels = {
                "measure": "Measure {}",
                "relationship": "Relationship {}",
                "grain": "What one row is",
                "question": "Verified question “{}”",
            }
            for problem in self._problems(user, record, entry, columns, others):
                subject = labels.get(problem["kind"], "The default date").format(problem["name"])
                result.append(
                    {
                        "file": semantics.FILE,
                        "code": "semantics",
                        "severity": "warning",
                        "node": record["node"],
                        "port": record["port"],
                        "key": key,
                        "message": f"{subject} of {record['name']} {problem['text']}",
                    }
                )
        return result

    # Reviewing a merge

    def reminders(
        self, worktree: str, before: tuple[Record, Record], after: tuple[Record, Record], changed: set[str]
    ) -> list[Record]:
        """What a merge into the main branch leaves to check on the datasets it computes.

        `before` and `after` are both versions with their compiled schemas, `changed` the nodes whose
        definition the merge changes. An output whose columns are not known tells nothing about them.
        """
        project_id = self.engine.projects.get(worktree)["project"]
        project = self.engine.store.get("project", project_id)
        if worktree != project["main"]:
            return []
        result = []
        for record in self.engine.store.published_datasets(project_id):
            (old, schemas), (new, compiled) = before, after
            output = (record["node"], record["port"])
            was, source = self.datasets.source(old, record), self.datasets.source(new, record)
            if was is None:
                continue
            _, written = semantics.defined(old, *output)
            _, entry = semantics.defined(new, *output)
            names = {
                name: [column["name"] for column in version["outputs"].get(at, [])]
                or version["written"].get(at, [])
                for name, version, at in (("before", schemas, was), ("after", compiled, source))
            }
            # What computes the output: its node, or the nodes of its component before it.
            within = {
                node
                for node in reachable({was[0]}, schemas["edges"], upstream=True)
                if node == was[0] or in_subtree(node, record["node"])
            }
            meanings = [
                [documentation(bundle, section).get(":".join(output)) for section in ("datasets", "columns")]
                for bundle in (old, new)
            ]
            broken = []
            if names["after"]:
                known = [problem_key(p) for p in self._broken(written, names["before"])]
                broken = [
                    problem
                    for problem in self._broken(entry, names["after"])
                    if not names["before"] or problem_key(problem) not in known
                ]
            known_columns = {*names["before"], *record["shown"], *record["hidden"]}
            reminder = {
                "removed": source is None,
                "outdated": source is not None
                and bool(within & changed)
                and written == entry
                and meanings[0] == meanings[1],
                "broken": broken,
                "new_columns": [
                    name for name in names["after"] if names["before"] and name not in known_columns
                ],
            }
            if any(reminder.values()):
                result.append(
                    {
                        "id": record["id"],
                        "name": record["name"],
                        "node": record["node"],
                        "port": record["port"],
                        **reminder,
                    }
                )
        return result

    @staticmethod
    def _broken(entry: Record, columns: list[str]) -> list[Record]:
        """The definitions that name a column missing from an output, with the first one they lack."""
        result = []
        for measure in entry.get("measures", []):
            try:
                measures.columns_read(measure["formula"], columns)
            except Problem as error:
                if isinstance(error.detail, dict) and error.detail.get("code") == "formula_unknown_column":
                    result.append(
                        {"kind": "measure", "name": measure["name"], "column": error.detail["column"]}
                    )
        named = [("relationship", r["name"], list(r["columns"])) for r in entry.get("relationships", [])]
        named += [
            ("grain", "", entry.get("grain", [])),
            ("date", "", [entry["date"]] if entry.get("date") else []),
        ]
        # The columns of another dataset, such as `customers.segment`, are not this output's.
        named += [
            ("question", q["question"], [c for c in semantics.question_columns(q["query"]) if "." not in c])
            for q in entry.get("questions", [])
        ]
        for kind, name, used in named:
            if missing := next((column for column in used if column not in columns), None):
                result.append({"kind": kind, "name": name, "column": missing})
        return result

    # Checking what an editor writes

    def check_measure(
        self, user: Record, worktree: str, node: str, port: str, formula: str, compute: bool
    ) -> Record:
        """The columns and type of a formula, and its value on the copy when someone asks for it."""
        record = self.record_of(worktree, node, port)
        columns, others = self.columns(worktree, self.engine.projects.snapshot(worktree), record)
        types = {column["name"]: column["type"] for column in columns if column["type"]}
        names = [column["name"] for column in columns]
        read = measures.columns_read(formula, names, others["excluded"])
        result: Record = {
            "columns": read,
            "type": measures.value_type(formula, types) if set(read) <= types.keys() else None,
            # Readers get the measure once someone shows these columns.
            "new": [name for name in read if name in others["new"]],
        }
        if compute:
            result |= self._measured(user, record["id"], formula)
        return result

    def _measured(self, user: Record, identity: str, formula: str) -> Record:
        def sql(records: list[Record]) -> str:
            types = self.types(records[0])
            measures.columns_read(formula, types)
            return measures.measure_query(Request(Relation(identity, types), [("value", formula)]))

        answer, records = self._answer(user, [identity], sql)
        return {
            "value": clean(answer[0]),
            "rows": records[0]["data"]["count"],
            "updated": records[0]["data"]["updated"],
        }

    def _answer(self, user: Record, identities: list[str], sql: Any) -> tuple[tuple[Any, ...], list[Record]]:
        """The first row of a query on copies, again when a run replaces one of them meanwhile."""
        for _ in range(3):
            records = [self.datasets.get(user, identity) for identity in identities]
            for record in records:
                if record["data"] is None:
                    raise Problem(
                        "This dataset has no data yet: it waits for the next run",
                        409,
                        {"code": "published_dataset_waiting"},
                    )
            try:
                answer = self.catalog.run(sql(records), {record["id"]: record for record in records}, 1)
            except MissingCopy:
                continue
            return answer.rows[0], records
        raise Problem(
            "The copy of this dataset is missing. The next run restores it.",
            409,
            {"code": "published_copy_missing"},
        )

    def check_relationship(
        self, user: Record, worktree: str, node: str, port: str, dataset: str, columns: dict[str, str]
    ) -> Record:
        """How many rows of a dataset match one of another, or a Problem when some would be repeated."""
        record = self.record_of(worktree, node, port)
        relationship = {"name": dataset, "dataset": dataset, "columns": columns}

        def sql(records: list[Record]) -> str:
            base, target = records
            self._join(base, relationship, target)
            left, right = (qi(name) for name in ("a", "b"))
            matched = " AND ".join(
                f"{left}.{qi(own)} = {right}.{qi(other)}" for own, other in columns.items()
            )
            return (
                f"SELECT count(*) FROM {qi(base['id'])} AS {left} "
                f"SEMI JOIN {qi(target['id'])} AS {right} ON {matched}"
            )

        answer, records = self._answer(user, [record["id"], dataset], sql)
        return {
            "rows": records[0]["data"]["count"],
            "matched": answer[0],
            "updated": min(item["data"]["updated"] for item in records),
        }
