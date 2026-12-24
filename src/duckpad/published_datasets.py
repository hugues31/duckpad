"""Published datasets: outputs offered to readers, apart from the project that computes them.

A dataset names one output of a project's main branch. Readers get a copy of its shown columns,
which a run replaces once it succeeded. The rule that decides which runs count is in `feeds`; what
an account may see of a dataset is decided in `visible`, `view` and nowhere else.

(`catalog.py` holds connections and environments, `data_catalog.py` the tables of connections, and
`execution/publication.py` the results a run makes current in its own session.)
"""

from __future__ import annotations

import copy
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, TypeVar

import duckdb
import sqlglot
from sqlalchemy.exc import IntegrityError
from sqlglot import exp

from . import semantics, variables
from .access import LEVELS
from .bundle import bundle_to_files, files_to_bundle
from .catalog import redact
from .column_documentation import column_types, described_columns, described_datasets, resolve_sources
from .components import expand, expand_for
from .data_catalog import fold_text
from .datasets import Context, Dataset
from .execution.launches import launch_scope
from .execution.samples import LINEAGE_TIMEOUT, reading
from .graph import output_ports, reachable
from .node_names import node_name_parts
from .project_schema import documentation
from .published_copies import MissingCopy, PublishedCopies, remove_database, write_copy
from .types import Record, SQLCursor
from .util import Problem, digest, error_detail, failure, jsonable, now, qi, uid

if TYPE_CHECKING:
    from .engine import Engine
    from .execution.launches import Execution

logger = logging.getLogger(__name__)
T = TypeVar("T")

# How long a change of a dataset waits for a run that is replacing its copy.
UPDATE_WAIT = 60.0
# A page of rows a reader can ask for.
MAX_ROWS = 1000
# Fingerprints and descriptions of recent versions, so that a page view computes neither again.
MAX_CACHED = 128


@dataclass
class Update:
    """What a run found for one dataset: a new copy, the same one confirmed, or an error."""

    dataset: str
    node: str
    entry: Record
    data: Record | None = None
    # The file of `data` was written by this run.
    written: bool = False
    failure: Record | None = None


@dataclass
class Staging:
    """The copies a run wrote, which readers get only if it ends as a success."""

    project: str
    updates: list[Update] = field(default_factory=list)
    locks: ExitStack = field(default_factory=ExitStack)
    # Copies to delete once the engine lock is released.
    replaced: list[Record] = field(default_factory=list)
    # Datasets whose readers got a new copy.
    updated: list[str] = field(default_factory=list)


def unique_key(statement: Record) -> list[str] | None:
    """The columns that a test proves unique: it returns the values found on several rows.

    `SELECT k FROM output GROUP BY k HAVING count(*) > 1` has no row when `k` identifies one.
    """
    try:
        tree = sqlglot.parse_one(statement["sql"], read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    # Any other clause, a subquery or a sample could leave out some rows of the output.
    clauses = {name for name, value in tree.args.items() if value} - {"order"}
    if not isinstance(tree, exp.Select) or clauses != {"expressions", "from_", "group", "having"}:
        return None
    source, group, having = tree.args["from_"].this, tree.args["group"], tree.args["having"]
    if not isinstance(source, exp.Table) or source.args.get("sample") or not isinstance(having.this, exp.GT):
        return None
    counted, bound = having.this.left, having.this.right
    if not isinstance(counted, exp.Count) or not isinstance(counted.this, exp.Star) or bound.name != "1":
        return None
    keys = group.expressions
    if not keys or not all(isinstance(key, exp.Column) for key in keys):
        return None
    return [key.name for key in keys]


class PublishedDatasets:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.store, self.projects = engine.store, engine.projects
        self.copies = PublishedCopies(
            engine.store.paths, isolated=engine.isolated, resources=engine.pool.sql_resources
        )
        self.guard = threading.Lock()
        # One lock per dataset, held while its copy is written: always taken before the engine lock.
        self.locks: dict[str, threading.Lock] = {}
        self.cache: OrderedDict[str, Any] = OrderedDict()
        self._clean()

    def _clean(self) -> None:
        current: dict[str, set[str]] = {}
        for record in self.store.published_datasets():
            copies = current.setdefault(record["project"], set())
            if record["data"]:
                copies.add(record["data"]["id"])
        self.copies.clean(current)

    def close(self) -> None:
        self.copies.close()

    # Which runs update a dataset

    def feeds(self, run: Record) -> bool:
        """Whether a run can update the datasets of its project, once it succeeded.

        It runs in the environment that feeds the catalog, on a version of the main branch: from
        the main branch itself, or by a Job that targets the main branch or a tag of its history.
        """
        environment = self.engine.catalog.catalog_environment()
        project = self.store.get("project", run["project"])
        if environment is None or project is None or run["environment"] != environment["id"]:
            return False
        main = self.store.get("worktree", project["main"])
        job = run.get("job")
        if job is None:
            return run["worktree"] == main["id"]
        if job.get("branch") is not None and job["branch"] != main["branch"]:
            return False
        head = "refs/heads/" + main["branch"]
        return self.projects.versioning.ancestor(main["path"], run["commit"], head)

    def replaced(
        self,
        worktree: str,
        environment: str,
        target: str | None = None,
        ancestors: bool = False,
        *,
        job: Record | None = None,
        commit: str | None = None,
    ) -> list[Record]:
        """The datasets that a run launched now would replace if it succeeds.

        A Job passes the `commit` it would run, and `job` with the branch it targets, if any.
        """
        branch = self.projects.get(worktree)
        records = self.store.published_datasets(branch["project"])
        run = {
            "project": branch["project"],
            "worktree": worktree,
            "environment": environment,
            "job": job,
            "commit": commit,
        }
        if not records or not self.feeds(run):
            return []
        bundle = (
            files_to_bundle(self.projects.revision_files(branch["path"], commit))
            if commit
            else self.projects.snapshot(worktree)["bundle"]
        )
        if bundle is None:
            return []
        nodes, edges, boundaries = expand_for(bundle, environment)
        scope = launch_scope(nodes, edges, target, ancestors)
        return [
            {"id": record["id"], "name": record["name"]}
            for record in records
            if (source := output_ports(nodes, boundaries, record["node"]).get(record["port"]))
            and source[0] in scope
        ]

    # Updating copies

    @contextmanager
    def updating(
        self, datasets: Iterable[str], canceled: Callable[[], bool] | None = None
    ) -> Generator[None, None, None]:
        """Hold datasets while their copies change; a run waits until it is canceled."""
        held: list[threading.Lock] = []
        end = time.monotonic() + UPDATE_WAIT
        try:
            for identity in sorted(datasets):
                with self.guard:
                    lock = self.locks.setdefault(identity, threading.Lock())
                while not lock.acquire(timeout=0.1):
                    if canceled is not None:
                        if canceled():
                            raise Problem("Execution canceled", 409)
                    elif time.monotonic() > end:
                        raise Problem(
                            "A run is updating this dataset. Try again in a moment.",
                            409,
                            {"code": "published_dataset_busy"},
                        )
                held.append(lock)
            yield
        finally:
            for lock in reversed(held):
                lock.release()

    def stage(self, execution: Execution, announce: Callable[[], None]) -> Staging | None:
        """Write the copies of the datasets that a successful run computed or kept valid.

        Readers keep the current copies until `commit`. A copy that cannot be written never fails
        the run: it is reported on the dataset, in the node's Log and in the server log.
        `announce` is called before anything is written.
        """
        run = execution.run
        records = self.store.published_datasets(run["project"])
        if not records or not self.feeds(run):
            return None
        _, _, boundaries = expand(execution.bundle, tolerant=True)
        sources = {}
        for record in records:
            source = output_ports(execution.nodes, boundaries, record["node"]).get(record["port"])
            state = run["nodes"].get(source[0]) if source else None
            if source and state and state["status"] == "success":
                sources[record["id"]] = source
        if not sources:
            return None
        announce()
        staging = Staging(run["project"])
        created = {record["id"]: record["created"] for record in records}
        try:
            staging.locks.enter_context(self.updating(sources, lambda: execution.canceled))
            for identity, source in sources.items():
                # Read again under its lock: its columns can have changed meanwhile.
                record = self.store.get("published_dataset", identity)
                if execution.canceled:
                    break
                if record is None or record["created"] != created[identity]:
                    # Unpublished meanwhile, and maybe published again for another output.
                    continue
                if not (record["data"] and record["data"]["started"] >= run["started"]):
                    staging.updates.append(self._stage(execution, record, source))
        except BaseException:
            self.release(staging)
            raise
        return staging

    def _stage(self, execution: Execution, record: Record, source: tuple[str, str]) -> Update:
        run, context = execution.run, execution.context
        node, port = source
        state = run["nodes"][node]
        entry: Record = {"id": record["id"], "name": record["name"], "status": "updated"}
        state.setdefault("published_datasets", []).append(entry)
        update = Update(record["id"], node, entry)
        try:
            output = state.get("outputs", {}).get(port)
            with context.lock:
                dataset = context.datasets.get(output["id"]) if output else None
            if dataset is None or dataset.partition or dataset.incomplete:
                raise Problem(
                    "This output is split into partitions: publish the node that collects them",
                    409,
                    {"code": "published_output_partitioned"},
                )
            columns = self._shown(record, dataset)
            current = record["data"]
            if current and self._holds(record, dataset, columns):
                # The run kept the result that the copy already holds.
                entry["status"] = "unchanged"
                update.data = {**current, **self._result(dataset, columns, source)}
            else:
                assert execution.cursor is not None
                file = self._write(execution.cursor, context, dataset, columns, run["project"])
                update.data, update.written = {**file, **self._result(dataset, columns, source)}, True
        except Exception as error:
            message = redact(str(error), execution.secrets)
            entry.update(status="failed", **failure(message, error_detail(error)))
            update.failure = failure(message, error_detail(error))
            if not execution.canceled:
                logger.error(
                    "Cannot update published dataset %s from run %s: %s", record["id"], run["id"], message
                )
        return update

    def commit(self, staging: Staging, run: Record) -> None:
        """Give readers every new copy of a finished run at once. Call it under the engine lock."""
        try:
            with self.store.transaction():
                for update in staging.updates:
                    record = self.store.get("published_dataset", update.dataset)
                    current = record["data"] if record else None
                    if record is None or (current and current["started"] >= run["started"]):
                        # Unpublished while the run was finishing.
                        if update.written:
                            staging.replaced.append(update.data or {})
                        continue
                    if update.data is None:
                        record["failure"] = {
                            **(update.failure or {}),
                            "at": run["finished"],
                            "run": run["id"],
                        }
                    else:
                        record["data"] = jsonable({**update.data, **self._provenance(run, update.data)})
                        record["failure"] = None
                        if update.written:
                            staging.updated.append(update.dataset)
                            if current:
                                staging.replaced.append(current)
                    self.store.put("published_dataset", update.dataset, record)
        except Exception:
            logger.exception("Cannot record the published datasets of run %s", run["id"])
            staging.replaced = [u.data for u in staging.updates if u.written and u.data]
            staging.updated = []
        staging.updates = []

    @staticmethod
    def abandon(staging: Staging, run: Record) -> None:
        """Forget the copies of a run that was canceled after all, before `release`."""
        staging.replaced.extend(u.data for u in staging.updates if u.written and u.data)
        staging.updates = []
        for state in run["nodes"].values():
            state.pop("published_datasets", None)

    def release(self, staging: Staging) -> None:
        """Delete unused copies and let other changes of these datasets proceed."""
        try:
            unused = [u.data for u in staging.updates if u.written and u.data]
            for data in [*staging.replaced, *unused]:
                self.copies.retire(staging.project, data)
        finally:
            staging.locks.close()
        self.engine.questions.replay(staging.updated)

    def fill_waiting(self, run: Record) -> None:
        """Copy the results of a run that ended while someone was publishing its output."""
        waiting = [
            record["id"]
            for record in self.store.published_datasets(run["project"])
            # A copy that could not be written waits for the next run.
            if record["data"] is None and record["failure"] is None
        ]
        if waiting and self.feeds(run):
            for identity in waiting:
                with self.updating([identity]):
                    self._refresh(identity)

    @staticmethod
    def _shown(record: Record, dataset: Dataset) -> list[Record]:
        shown = set(record["shown"])
        columns = [column for column in dataset.columns if column["name"] in shown]
        if not columns:
            raise Problem(
                "The output has none of the shown columns any more",
                409,
                {"code": "published_columns_missing"},
            )
        return columns

    def _holds(self, record: Record, dataset: Dataset, columns: list[Record]) -> bool:
        """Whether the current copy, if its file is still there, has these columns of a result."""
        current = record["data"]
        return (
            current is not None
            and current["generation"] == dataset.id
            and {c["name"] for c in current["columns"]} == {c["name"] for c in columns}
            and self.copies.exists(record["project"], current)
        )

    @staticmethod
    def _result(dataset: Dataset, columns: list[Record], source: tuple[str, str]) -> Record:
        """What a copy remembers of the result it holds."""
        return {
            "generation": dataset.id,
            "computed_by": dataset.run,
            "source": list(source),
            "columns": columns,
            # Columns that a copy stores under another name, such as `rowid`.
            "stored": {
                c["name"]: dataset.stored(c["name"]) for c in columns if c["name"] in dataset.column_map
            },
            "available": dataset.columns,
            "count": dataset.count,
            "fingerprint": dataset.fingerprint,
            "bound_values": dataset.bound_values,
        }

    def _provenance(self, run: Record, data: Record) -> Record:
        """The run behind a copy, kept with it: retention deletes old runs."""
        node, port = data["source"]
        computed = run
        if data["computed_by"] != run["id"]:
            # A run that kept this result did not test it again.
            computed = self.store.get("run", data["computed_by"]) or run
        job = run.get("job")
        return {
            "run": run["id"],
            "worktree": run["worktree"],
            "environment": run["environment"],
            "commit": run["commit"],
            "branch": job.get("branch") if job else run["branch"],
            "tag": run.get("tag"),
            "job": {"slug": job["slug"], "name": job["name"]} if job else None,
            "launch_values": run.get("launch_values") or {},
            "started": run["started"],
            "updated": run["finished"],
            "tests": [
                # The count of failing rows and other messages can tell about excluded columns.
                {"name": result["origin"]["name"], "status": result["status"]}
                for result in computed["nodes"].get(node, {}).get("results", [])
                if result["origin"]["kind"] == "test" and result.get("output") in (None, port)
            ],
        }

    def _write(
        self, cursor: SQLCursor, context: Context, dataset: Dataset, columns: list[Record], project: str
    ) -> Record:
        """Write the shown columns of a live result to a new copy; returns its identity and size."""
        directory = self.store.paths.exports(context.worktree, context.environment) / ".temporary"
        temporary = directory / f"{uid('publish_')}.duckdb"
        try:
            write_copy(cursor, qi(dataset.relation), columns, dataset.column_map, temporary)
            return self.copies.adopt(project, temporary)
        except (duckdb.Error, OSError) as error:
            raise Problem(
                f"The copy could not be written: {self._without_path(error, temporary)}. "
                "Check the free disk space of the Duckpad server.",
                503,
                {"code": "published_copy_failed"},
            ) from error
        finally:
            remove_database(temporary)

    @staticmethod
    def _without_path(error: Exception, path: Path) -> str:
        """The cause of a failed write, without the server directory it happened in."""
        if isinstance(error, OSError):
            return error.strerror or type(error).__name__
        return str(error).replace(str(path), "the new copy")

    def _candidate(self, record: Record) -> tuple[Record, Context, Dataset, tuple[str, str]] | None:
        """The latest valid result that a run counting for this dataset computed or kept."""
        environment = self.engine.catalog.catalog_environment()
        project = self.store.get("project", record["project"])
        if environment is None or project is None:
            return None
        best = None
        for worktree in [project["main"], *(job["worktree"] for job in self.store.jobs(project["id"]))]:
            context = self.engine.pool.find(worktree, environment["id"])
            if context is None or getattr(context.db, "closed", context.db is None):
                continue
            bundle = self.projects.snapshot(worktree, committed=True)["bundle"]
            if bundle is None:
                continue
            nodes, _, boundaries = expand(bundle, tolerant=True)
            source = output_ports(nodes, boundaries, record["node"]).get(record["port"])
            if source is None:
                continue
            with context.lock:
                dataset = context.outputs.get(source[0], {}).get(source[1])
            if dataset is None or dataset.status != "valid" or dataset.partition or dataset.incomplete:
                continue
            run = self.store.latest_node_run(
                worktree, environment["id"], source[0], dataset=(source[1], dataset.id)
            )
            if run and (best is None or run["started"] > best[0]["started"]) and self.feeds(run):
                best = run, context, dataset, source
        return best

    def _refresh(self, identity: str) -> None:
        """Copy at once a valid result that counts, when it is newer or has columns the copy lacks.

        The caller holds the dataset. Without such a result, the next run updates the copy.
        """
        record = self.store.get("published_dataset", identity)
        if record is None:
            return
        current = record["data"]
        candidate = self._candidate(record)
        if candidate and (current is None or candidate[0]["started"] >= current["started"]):
            run, context, dataset, source = candidate
        elif current and (context := self.engine.pool.find(current["worktree"], current["environment"])):
            # The copy's own result can still hold a column that was excluded until now.
            with context.lock:
                dataset = context.datasets.get(current["generation"])
            if dataset is None:
                return
            run, source = None, tuple(current["source"])
        else:
            return
        try:
            columns = self._shown(record, dataset)
            if self._holds(record, dataset, columns):
                return
            with reading(context, [dataset], LINEAGE_TIMEOUT) as cursor:
                file = self._write(cursor, context, dataset, columns, record["project"])
        except Problem as error:
            if error.status == 409:
                # The result went away meanwhile: the run that replaces it updates the copy.
                return
            logger.error("Cannot copy published dataset %s: %s", identity, error)
            broken = {**failure(str(error), error_detail(error)), "at": now(), "run": None}
            self._replace(record, failure=broken)
            return
        result = {**file, **self._result(dataset, columns, source)}
        provenance = (
            self._provenance(run, result)
            if run
            else {key: value for key, value in (current or {}).items() if key not in result}
        )
        self._replace(record, data=jsonable({**result, **provenance}), failure=None)

    def _replace(self, record: Record, expected: str | None = None, **changes: Any) -> bool:
        """Change a dataset, and delete the copy this replaces. A new copy needs its lock.

        False when it was unpublished meanwhile, or is no longer at the `expected` revision.
        """
        with self.store.transaction():
            current = self.store.get("published_dataset", record["id"])
            if current is not None and expected not in (None, current["revision"]):
                current = None
            if current is not None:
                self.store.put("published_dataset", record["id"], {**current, **changes})
        if "data" in changes:
            unused = changes["data"] if current is None else current["data"]
            self.copies.retire(record["project"], unused)
            if current is not None:
                self.engine.questions.replay([record["id"]])
        return current is not None

    # What accounts see and change

    def visible(self, user: Record, record: Record) -> bool:
        return record["access"] == "everyone" or self.role(user, record["project"]) is not None

    def role(self, user: Record, project: str) -> str | None:
        return self.engine.access.role(user, project)

    def get(self, user: Record, identity: str, role: str | None = None) -> Record:
        """A dataset the account may read, or change with a project `role`."""
        record = self.store.get("published_dataset", identity)
        if record is None or not self.visible(user, record):
            raise Problem("Published dataset not found", 404, {"code": "published_dataset_not_found"})
        if role is not None:
            actual = self.role(user, record["project"])
            if actual is None or LEVELS[actual] < LEVELS[role]:
                raise Problem("Your project role does not allow this action", 403)
        return record

    def readable(self, user: Record) -> list[tuple[Record, Record | None]]:
        """The datasets an account may read, by name, each with its project for its members."""
        projects = {project["id"]: project for project in self.store.visible_projects(user)}
        return [
            (record, projects.get(record["project"]))
            for record in self.store.published_datasets()
            if record["project"] in projects or record["access"] == "everyone"
        ]

    def listing(self, user: Record, query: str = "") -> list[Record]:
        """The datasets an account may read, by name; `query` also searches what they mean."""
        terms = fold_text(query).split()
        result = []
        for record, project in self.readable(user):
            if terms:
                searched = self._searched(record)
                if not all(term in searched for term in terms):
                    continue
            result.append(
                {
                    "id": record["id"],
                    "name": record["name"],
                    "project": {"id": project["id"], "name": project["name"]} if project else None,
                    "waiting": record["data"] is None,
                    "failed": record["failure"] is not None,
                }
            )
        return result

    def of_project(self, project: str) -> list[Record]:
        """The published outputs of a project, for its members."""
        return [
            {key: record[key] for key in ("id", "name", "node", "port", "access")}
            for record in self.store.published_datasets(project)
        ]

    def _searched(self, record: Record) -> str:
        """The folded text that a catalog search reads: nothing about an excluded column."""
        meaning = self.definitions(record)
        columns = self.columns(record)
        texts = [record["id"], record["name"], meaning["description"]]
        texts += [part for c in columns for part in (c["name"], meaning["columns"].get(c["name"], ""))]
        others, measures = self.engine.semantics.words(record, meaning["semantics"])
        texts += [others, *(text for _, text in measures)]
        return fold_text(" ".join(texts))

    @staticmethod
    def columns(record: Record) -> list[Record]:
        """The columns readers get: those of the copy that are still shown."""
        shown = set(record["shown"])
        return [column for column in (record["data"] or {}).get("columns", []) if column["name"] in shown]

    def view(self, user: Record, record: Record) -> Record:
        """A dataset as its page shows it.

        Accounts outside the project get the copy's data, meaning and origin. They never get the
        project, its flow, its nodes, or the existence of the columns they cannot read.
        """
        role = self.role(user, record["project"])
        meaning = self.definitions(record)
        data, broken = record["data"], record["failure"]
        columns = self.columns(record)
        environment = data["environment"] if data else None
        if environment is None and (feeding := self.engine.catalog.catalog_environment()):
            environment = feeding["id"]
        result: Record = {
            "id": record["id"],
            "name": record["name"],
            "access": record["access"],
            "revision": record["revision"],
            "role": role,
            "description": meaning["description"],
            "columns": [{**c, "description": meaning["columns"].get(c["name"], "")} for c in columns],
            **self.engine.semantics.presented(user, record, meaning["semantics"]),
            "questions": self.engine.questions.presented(user, record, meaning["semantics"]),
            "environment": self.store.get("environment", environment) if environment else None,
            "environment_name": environment,
            "data": {
                key: data[key]
                for key in (
                    "id",
                    "count",
                    "size",
                    "updated",
                    "run",
                    "commit",
                    "branch",
                    "tag",
                    "job",
                    "launch_values",
                )
            }
            | {"tests": self.tests(user, record)}
            if data
            else None,
            "failure": {"at": broken["at"]} if broken else None,
            "project": None,
        }
        if role is None:
            return result
        project = self.store.get("project", record["project"])
        bundle = self._main(project)["bundle"]
        source = self.source(bundle, record)
        known = {*record["shown"], *record["hidden"]}
        result.update(
            project={"id": project["id"], "name": project["name"], "worktree": project["main"]},
            node=record["node"],
            port=record["port"],
            failure=broken,
            # Nothing is told about an output while the project files cannot be read.
            output_missing=bundle is not None and source is None,
            new_columns=[c["name"] for c in (data or {}).get("available", []) if c["name"] not in known],
            hidden_columns=[
                c["name"] for c in (data or {}).get("available", []) if c["name"] in record["hidden"]
            ],
            # Shown columns that the next update adds to the copy.
            expected_columns=[
                c["name"]
                for c in (data or {}).get("available", [])
                if c["name"] in record["shown"] and c not in columns
            ],
        )
        return result

    def tests(self, user: Record, record: Record) -> list[Record]:
        """The tests of the copy's data that an account may see, with their status."""
        if self.role(user, record["project"]) is None:
            return self._public_tests(record)
        return record["data"]["tests"]

    @staticmethod
    def _public_tests(record: Record) -> list[Record]:
        """The tests whose name, such as `email_present`, tells no excluded column."""

        def words(name: str) -> str:
            return "_" + re.sub(r"[\W_]+", "_", name.casefold()).strip("_") + "_"

        data = record["data"]
        known = {*record["hidden"], *(column["name"] for column in data["available"])}
        excluded = [words(name) for name in known - set(record["shown"])]
        return [test for test in data["tests"] if not any(name in words(test["name"]) for name in excluded)]

    def _main(self, project: Record) -> Record:
        return self.projects.snapshot(project["main"], committed=True)

    @staticmethod
    def source(bundle: Record | None, record: Record) -> tuple[str, str] | None:
        """The node and port that compute a published output in a version, or None without it."""
        if bundle is None:
            return None
        nodes, _, boundaries = expand(bundle, tolerant=True)
        source = output_ports(nodes, boundaries, record["node"]).get(record["port"])
        return (source[0], source[1]) if source else None

    # What a dataset means

    def cached(self, key: str, compute: Callable[[], T]) -> T:
        with self.guard:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        value = compute()
        with self.guard:
            self.cache[key] = value
            while len(self.cache) > MAX_CACHED:
                self.cache.popitem(last=False)
        return value

    def definitions(self, record: Record) -> Record:
        """The description of a dataset and of its columns, and its semantics as written.

        They come from the main branch while it computes the copy's data in the same way, so that a
        corrected description shows at once. Otherwise they are those of the version that produced
        the copy: new definitions wait for the data they describe.
        """
        project = self.store.get("project", record["project"])
        snapshot, data = self._main(project), record["data"]
        if data and not self._computes(snapshot, record):
            try:
                snapshot = self.projects.snapshot(project["main"], commit=data["commit"])
            except Problem:
                # A rewritten history lost the version of the copy.
                snapshot = {**snapshot, "bundle": None}
        if snapshot["bundle"] is None:
            return {"description": "", "columns": {}, "semantics": {}}
        _, entry = semantics.defined(snapshot["bundle"], record["node"], record["port"])
        environment = data["environment"] if data else self.environment()
        output = f"{record['node']}:{record['port']}"
        if environment not in self.engine.catalog.environment_names():
            # The descriptions of connections depend on the environment, those of the project do not.
            return {
                "description": documentation(snapshot["bundle"], "datasets").get(output, ""),
                "columns": documentation(snapshot["bundle"], "columns").get(output, {}),
                "semantics": entry,
            }
        return {**self._described(project["main"], environment, snapshot, output), "semantics": entry}

    def environment(self) -> str:
        """Where the results of the main branch are read when no copy tells it."""
        feeding = self.engine.catalog.catalog_environment()
        return feeding["id"] if feeding else self.engine.catalog.environment_names()[0]

    def _described(self, worktree: str, environment: str, snapshot: Record, output: str) -> Record:
        """The descriptions of an output, and the connection each column's description comes from."""

        def compute() -> dict[str, Record]:
            sources = resolve_sources(self.engine, worktree, environment, snapshot)
            datasets = described_datasets(
                self.engine, worktree, environment, snapshot, resolved_sources=sources
            )
            columns = described_columns(
                self.engine, worktree, environment, snapshot, resolved_sources=sources
            )
            result: dict[str, Record] = {}
            for key in datasets.keys() | columns.keys():
                origins = {}
                for name, item in columns.get(key, {}).items():
                    origin = item.get("inherited_from")
                    source = sources.get(f"{origin['node']}:{origin['port']}" if origin else key, {})
                    column = source.get("columns", {}).get(origin["column"] if origin else name, {})
                    if column.get("origin") in ("shared", "database"):
                        origins[name] = source["resource"]["connection_name"]
                result[key] = {
                    "description": datasets.get(key, {}).get("description", ""),
                    "columns": {name: item["description"] for name, item in columns.get(key, {}).items()},
                    "origins": origins,
                }
            return result

        key = digest(
            [
                "definitions",
                worktree,
                environment,
                snapshot["revision"],
                self.store.configuration_revision,
                self.store.shared_descriptions_revision,
            ]
        )
        return self.cached(key, compute).get(output, {"description": "", "columns": {}, "origins": {}})

    def _computes(self, snapshot: Record, record: Record) -> bool:
        """Whether a version computes the data of the copy, with the values its run used."""
        data = record["data"]
        if snapshot["bundle"] is None or self.source(snapshot["bundle"], record) != tuple(data["source"]):
            return False
        environment, fingerprints = data["environment"], self.engine.fingerprints
        manifest = fingerprints.manifest(data["worktree"], environment, snapshot["bundle"])

        def compute() -> dict[str, str]:
            bundle = copy.deepcopy(snapshot["bundle"])
            try:
                variables.apply_launch_values(bundle, data["launch_values"])
                return fingerprints.of(bundle, environment, computed=data["bound_values"], manifest=manifest)
            except Exception:
                logger.warning("Cannot compare main with dataset %s", record["id"], exc_info=True)
                return {}

        key = digest(
            [
                "fingerprints",
                snapshot["worktree"]["id"],
                snapshot["revision"],
                environment,
                data["launch_values"],
                data["bound_values"],
                manifest,
                self.store.configuration_revision,
            ]
        )
        return self.cached(key, compute).get(data["source"][0]) == data["fingerprint"]

    # Publishing

    def _columns(self, project: Record, source: tuple[str, str], data: Record | None) -> list[Record]:
        return self.known_columns(project["main"], self._main(project), source, data)

    def known_columns(
        self, worktree: str, snapshot: Record, source: tuple[str, str], data: Record | None
    ) -> list[Record]:
        """The columns of an output as far as results, history and saved code tell, without a run."""
        environment = self.environment()
        node, port = source
        live = []
        for context in sorted(self.engine.pool.all(worktree), key=lambda c: c.environment != environment):
            with context.lock:
                if dataset := context.outputs.get(node, {}).get(port):
                    live.append(dataset)
        known: list[Record] = next((d.columns for d in live if d.status == "valid"), [])
        if not known:
            try:
                types = column_types(self.engine, worktree, environment, snapshot)
                known = [{"name": n, "type": t} for n, t in types.get(f"{node}:{port}", {}).items()]
            except Problem:
                pass
        if not known:
            stored = self.store.latest_outputs(worktree, environment, node) or {}
            known = stored.get("outputs", {}).get(port, {}).get("columns", [])
        if not known and live:
            known = live[0].columns
        names = {column["name"] for column in known}
        # A Job can publish an earlier version, whose columns the main branch no longer has.
        return [*known, *(c for c in (data or {}).get("available", []) if c["name"] not in names)]

    def _output(self, project: Record, node: str, port: str) -> tuple[tuple[str, str], Record]:
        """The source of an output on the main branch, refused when it cannot be published."""
        snapshot = self._main(project)
        if snapshot["bundle"] is None:
            raise Problem("Project files are invalid", 422, snapshot["diagnostics"])
        nodes, edges, boundaries = expand_for(snapshot["bundle"], self.environment())
        source = output_ports(nodes, boundaries, node).get(port)
        if source is None:
            raise Problem(
                "Merge this output into the main branch before publishing it",
                409,
                {"code": "published_output_unmerged"},
            )
        if nodes[source[0]].get("partitioned"):
            after = reachable({source[0]}, edges, upstream=False)
            collectors = [key for key in nodes if key in after and nodes[key].get("partition_collect_inputs")]
            raise Problem(
                "This output is split into partitions: publish the node that collects them",
                409,
                {
                    "code": "published_output_partitioned",
                    "collectors": [
                        {"node": key, "name": node_name_parts(snapshot["bundle"], key)} for key in collectors
                    ],
                },
            )
        return source, snapshot

    def proposal(self, user: Record, worktree: str, node: str, port: str) -> Record:
        """What the Publish dialog shows for an output, seen from any branch of its project."""
        branch = self.projects.get(worktree)
        project = self.store.get("project", branch["project"])
        role = self.role(user, project["id"])
        record = next(
            (
                r
                for r in self.store.published_datasets(project["id"])
                if (r["node"], r["port"]) == (node, port)
            ),
            None,
        )
        result: Record = {
            "dataset": {key: record[key] for key in ("id", "name", "access", "shown", "hidden", "revision")}
            if record
            else None,
            "can_publish": role is not None and LEVELS[role] >= LEVELS["editor"],
            "can_open": role == "admin",
            "environment": self.engine.catalog.catalog_environment(),
            "refused": None,
        }
        try:
            source, snapshot = self._output(project, node, port)
        except Problem as error:
            if (detail := error_detail(error)) is None:
                raise
            return {**result, "refused": detail}
        columns = self._columns(project, source, record["data"] if record else None)
        meaning = self._described(project["main"], self.environment(), snapshot, f"{node}:{port}")
        evidence = self.evidence(project, source)
        return {
            **result,
            "description": meaning["description"],
            "columns": [
                {
                    **column,
                    "description": meaning["columns"].get(column["name"], ""),
                    "described_by": meaning["origins"].get(column["name"]),
                }
                for column in columns
            ],
            **evidence,
            "semantics": self.engine.semantics.proposed(user, project, record, node, port),
        }

    def evidence(self, project: Record, source: tuple[str, str]) -> Record:
        """The latest run that counts for an output, and the key its tests prove."""
        environment = self.engine.catalog.catalog_environment()
        latest: Record | None = None
        if environment:
            for worktree in [project["main"], *(j["worktree"] for j in self.store.jobs(project["id"]))]:
                run = self.store.latest_node_run(worktree, environment["id"], source[0])
                if run and (latest is None or run["started"] > latest["started"]) and self.feeds(run):
                    latest = run
        if latest is None:
            return {"last_run": None, "key": None}
        state = latest["nodes"][source[0]]
        computed = latest
        if kept := state.get("kept"):
            computed = self.store.get("run", kept["run"]) or latest
        evidence = computed["nodes"].get(source[0], {})
        passed = {
            r["origin"]["name"]: r["status"] for r in evidence.get("results", []) if r["origin"].get("name")
        }
        key = None
        for statement in evidence.get("statements", []):
            name = statement.get("test_name")
            if name not in passed or statement.get("message_output") not in (None, source[1]):
                continue
            if columns := unique_key(statement):
                key = {"columns": columns, "test": name, "passed": passed[name] == "ok"}
                break
        return {
            "last_run": {
                "id": latest["id"],
                "status": latest["status"],
                "finished": latest["finished"],
                "count": state.get("outputs", {}).get(source[1], {}).get("count"),
            },
            "key": key,
        }

    @staticmethod
    def _check_columns(shown: list[str], hidden: list[str], known: Iterable[str]) -> None:
        if not shown:
            raise Problem("Show at least one column", 422)
        if len({*shown, *hidden}) != len(shown) + len(hidden):
            raise Problem("Choose each column once, shown or excluded", 422)
        if unknown := {*shown, *hidden} - set(known):
            raise Problem(f"Unknown columns: {', '.join(sorted(unknown))}", 422)

    def _check_access(self, user: Record, project: str, access: str) -> None:
        if access == "everyone" and self.role(user, project) != "admin":
            raise Problem(
                "Only a project administrator can open a dataset to everyone on this instance",
                403,
                {"code": "published_access_admin_only"},
            )

    def publish(self, user: Record, project_id: str, data: Any) -> Record:
        """Publish an output of the main branch, and copy its valid result when one counts."""
        project = self.store.get("project", project_id)
        self._check_access(user, project_id, data.access)
        source, snapshot = self._output(project, data.node, data.port)
        columns = self._columns(project, source, None)
        if not columns:
            raise Problem(
                "Run this output once: its columns are not known yet",
                409,
                {"code": "published_columns_unknown"},
            )
        self._check_columns(data.shown, data.hidden, (c["name"] for c in columns))
        record = {
            "project": project_id,
            "node": data.node,
            "port": data.port,
            "name": data.name,
            "access": data.access,
            "shown": data.shown,
            "hidden": data.hidden,
            "created": now(),
            "revision": uid(),
            "data": None,
            "failure": None,
        }
        self._check_free(data.id, record)
        if data.description is not None:
            self._describe(project, snapshot, f"{data.node}:{data.port}", data.description)
        with self.updating([data.id]):
            try:
                with self.store.transaction():
                    self._check_free(data.id, record)
                    self.store.put("published_dataset", data.id, record)
            except IntegrityError as error:
                raise Problem("This output is already published", 409) from error
            logger.info(
                "Published dataset %s created by %s: access %s", data.id, user["username"], data.access
            )
            self._refresh(data.id)
        return self.view(user, self.get(user, data.id))

    def _check_free(self, identity: str, record: Record) -> None:
        if self.store.get("published_dataset", identity):
            raise Problem(
                f"Another published dataset already uses the identifier {identity}",
                409,
                {"code": "published_identifier_taken", "id": identity},
            )
        for other in self.store.published_datasets(record["project"]):
            if (other["node"], other["port"]) == (record["node"], record["port"]):
                raise Problem(
                    "This output is already published",
                    409,
                    {"code": "published_output_exists", "id": other["id"]},
                )

    def _describe(self, project: Record, snapshot: Record, output: str, text: str) -> None:
        """Save the description written in the dialog with the project, on its main branch."""
        shown = self._described(project["main"], self.environment(), snapshot, output)["description"]
        if text == shown:
            return
        with self.projects.locked(project["main"]):
            current = self.projects.snapshot(project["main"])
            if current["bundle"] is None:
                raise Problem("Project files are invalid", 422, current["diagnostics"])
            bundle = current["bundle"]
            docs = bundle["documentation"]
            section = docs.setdefault("datasets", {}) if isinstance(docs, dict) else None
            if not isinstance(section, dict):
                raise Problem("documentation.json: fix the datasets section before describing an entry", 422)
            if text:
                section[output] = text
            else:
                section.pop(output, None)
            self.projects.write(project["main"], current["revision"], bundle_to_files(bundle))

    def update(self, user: Record, identity: str, changes: Any) -> Record:
        """Rename a dataset, or change who reads it and which columns.

        Excluding a column rewrites the copy before this returns. A column shown again is copied
        at once when its result is still there; otherwise the next run brings it.
        """
        self.get(user, identity, "editor")
        stale = Problem("This dataset changed; reload before saving", 409)
        # Only the columns depend on the copy: closing a dataset never waits for a run writing it.
        with self.updating([identity] if changes.shown is not None else []):
            record = self.get(user, identity, "editor")
            if record["revision"] != changes.revision:
                raise stale
            changed: Record = {"revision": uid()}
            if changes.name is not None:
                changed["name"] = changes.name
            if changes.access is not None and changes.access != record["access"]:
                self._check_access(user, record["project"], changes.access)
                changed["access"] = changes.access
            if changes.shown is not None:
                changed.update(self._choose(record, changes.shown, changes.hidden or []))
            if not self._replace(record, changes.revision, **changed):
                self.get(user, identity, "editor")
                raise stale
            logger.info(
                "Published dataset %s changed by %s: %s",
                identity,
                user["username"],
                ", ".join(sorted(changed.keys() - {"revision", "data"})) or "nothing",
            )
            if changes.shown is not None:
                # No stored answer keeps a value of a column that was just excluded.
                self.engine.questions.forget(identity, set(changes.shown))
                self._refresh(identity)
        return self.view(user, self.get(user, identity))

    def _choose(self, record: Record, shown: list[str], hidden: list[str]) -> Record:
        """The new column choice of a dataset, with a copy that holds no excluded column."""
        data = record["data"]
        project = self.store.get("project", record["project"])
        source = self.source(self._main(project)["bundle"], record)
        known = [c["name"] for c in (self._columns(project, source, data) if source else [])]
        known += [c["name"] for c in (data or {}).get("available", [])]
        self._check_columns(shown, hidden, [*known, *record["shown"], *record["hidden"]])
        result: Record = {"shown": shown, "hidden": hidden}
        if data:
            kept = [column for column in data["columns"] if column["name"] in shown]
            if not kept:
                result["data"] = None
            elif len(kept) < len(data["columns"]):
                try:
                    file = self.copies.project(record["project"], data, kept)
                except (duckdb.Error, OSError, MissingCopy) as error:
                    logger.error("Cannot exclude columns of dataset %s: %s", record["id"], error)
                    raise Problem(
                        "The copy could not be rewritten, so no column was excluded. "
                        "Check the free disk space of the Duckpad server.",
                        503,
                        {"code": "published_rewrite_failed"},
                    ) from error
                stored = {name: value for name, value in data["stored"].items() if name in shown}
                result["data"] = {**data, **file, "columns": kept, "stored": stored}
        return result

    def unpublish(self, user: Record, identity: str) -> None:
        """Stop offering an output, and delete its copy once those reading it are done."""
        self.get(user, identity, "editor")
        with self.store.transaction():
            record = self.store.get("published_dataset", identity)
            self.store.delete("published_dataset", identity)
        if record:
            logger.info("Published dataset %s deleted by %s", identity, user["username"])
            self.engine.questions.forget(identity)
            self.copies.retire(record["project"], record["data"])

    # Reading

    def read(self, user: Record, identity: str, read: Callable[[Record, Record, list[Record]], T]) -> T:
        """Read the current copy, again if it is replaced between its choice and its opening."""
        for _ in range(3):
            record = self.get(user, identity)
            if record["data"] is None:
                raise Problem(
                    "This dataset has no data yet: it waits for the next run",
                    409,
                    {"code": "published_dataset_waiting"},
                )
            try:
                return read(record, record["data"], self.columns(record))
            except MissingCopy:
                continue
        raise Problem(
            "The copy of this dataset is missing. The next run restores it.",
            409,
            {"code": "published_copy_missing"},
        )

    def rows(self, user: Record, identity: str, offset: int, limit: int) -> Record:
        """A page of the copy, in the order the output had."""

        def read(record: Record, data: Record, columns: list[Record]) -> Record:
            offset_, limit_ = max(0, offset), max(1, min(limit, MAX_ROWS))
            return {
                "data": data["id"],
                "count": data["count"],
                "offset": offset_,
                "columns": columns,
                "rows": self.copies.rows(record["project"], data, columns, offset_, limit_),
            }

        return self.read(user, identity, read)

    def export(self, user: Record, identity: str, format: str) -> tuple[ExitStack, BinaryIO]:
        """The copy as a file, open until the caller closes the returned stack."""

        def read(record: Record, data: Record, columns: list[Record]) -> tuple[ExitStack, BinaryIO]:
            opened = ExitStack()
            stream = opened.enter_context(self.copies.export(record["project"], data, columns, format))
            return opened, stream

        return self.read(user, identity, read)
