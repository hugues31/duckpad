"""Run lifecycle and orchestration of execution services."""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext, suppress
from contextvars import copy_context
from typing import TYPE_CHECKING, cast

import duckdb

from ..catalog import Catalog, redact
from ..partition_runs import PartitionRun
from ..projects import Projects
from ..store import Store
from ..types import Record, RunToken
from ..util import Problem, error_detail, failure, now, uid
from .contexts import ContextPool, interrupt
from .exports import Exports
from .fingerprints import Fingerprints
from .journal import RunJournal, execution_outcome
from .launches import LaunchPlanner
from .nodes import NodeExecutor
from .values import RunValues

if TYPE_CHECKING:
    from ..published_datasets import PublishedDatasets, Staging
    from .launches import Execution

logger = logging.getLogger(__name__)
# Expiring runs scans every retained reference, so it waits for this many excess runs.
RETENTION_SLACK = 100


class Runner:
    def __init__(
        self,
        store: Store,
        projects: Projects,
        catalog: Catalog,
        pool: ContextPool,
        exports: Exports,
        fingerprints: Fingerprints,
        lock: threading.RLock,
        active: dict[str, RunToken],
    ) -> None:
        self.store, self.projects, self.catalog = store, projects, catalog
        self.pool, self.exports, self.fingerprints = pool, exports, fingerprints
        self.lock, self.active = lock, active
        self.journal = RunJournal(store, pool, exports, active)
        self.planner = LaunchPlanner(
            store, projects, catalog, pool, exports, fingerprints, lock, self.journal
        )
        self.nodes = NodeExecutor(store, projects, pool, exports, fingerprints, lock, self.journal)
        self.values = RunValues(fingerprints, lock, self.journal)
        # Set by the engine, which publishes the results of successful runs to their readers.
        self.publisher: PublishedDatasets | None = None
        self.threads: list[threading.Thread] = []
        self.closing = False

    def launch(
        self,
        worktree: str,
        environment: str,
        target: str | None = None,
        entry_point: str = "api",
        *,
        requester: Record | None = None,
        approval: Record | None = None,
        job: Record | None = None,
        external_trigger: Record | None = None,
        idempotency: Record | None = None,
        partition_selection: Record | None = None,
        partition_execution: Record | None = None,
        ancestors: bool = False,
        reuse: bool = False,
        guard: Callable[[], Record | None] | None = None,
        launch_values: Record | None = None,
    ) -> Record:
        """Admit a run and start it in a thread; its preparation happens there.

        `reuse` keeps the valid results in the scope instead of computing them again.

        `approval` names an agent's run request and the person who approved it.

        `guard` runs once the worktree is reserved, outside the engine lock, and can still refuse
        the launch. From the reservation on, changes that reset execution state, such as Python
        policy changes or connection deletions, are refused until the run ends. A guard that
        returns a snapshot from `projects.flush` hands the run the definitions it checked: the run
        executes them instead of capturing the branch again, so a later save never reaches it.
        """
        record = self.projects.get(worktree)
        if record.get("read_only") and job is None:
            raise Problem("Launch this worktree from its Job", 403)
        admission = self.planner.check_launch(
            worktree,
            environment,
            target,
            entry_point,
            partition_selection,
            partition_execution,
            ancestors,
            launch_values,
        )
        token: RunToken = {"id": uid("run_"), "cancel": threading.Event(), "cursor": None}
        run = self.planner.pending(
            record,
            admission,
            token,
            worktree,
            environment,
            target,
            entry_point,
            requester,
            job,
            external_trigger,
            ancestors,
        )
        if launch_values:
            run["launch_values"] = copy.deepcopy(launch_values)
        if approval:
            run["approval"] = copy.deepcopy(approval)
        # Without a guard, the reservation, visible record and thread registration are atomic with
        # cancellation and close. A guard runs between them, outside the lock.
        with nullcontext() if guard else self.lock:
            with self.lock:
                if self.closing:
                    raise Problem("The execution service is shutting down", 503)
                self.planner.reserve(worktree, environment, token)
            try:
                captured = guard() if guard else None
                with self.lock:
                    if self.closing:
                        raise Problem("The execution service is shutting down", 503)
                    self.journal.persist(run, [], idempotency=idempotency)
                    thread = threading.Thread(
                        target=copy_context().run,
                        args=(
                            self._execute,
                            token,
                            run,
                            target,
                            partition_selection,
                            partition_execution,
                            ancestors,
                            reuse,
                            captured,
                        ),
                        name=token["id"],
                        daemon=True,
                    )
                    self.threads = [t for t in self.threads if t.is_alive()] + [thread]
                    thread.start()
            except Exception:
                with self.lock:
                    if self.active.get(worktree) is token:
                        self.active.pop(worktree)
                raise
        return cast(Record, self.store.get("run", token["id"]))

    def cancel(self, run_id: str) -> Record:
        run = self.store.get("run", run_id)
        if not run:
            raise Problem("Execution not found", 404)
        with self.lock:
            token = self.active.get(run["worktree"])
            if not token or token["id"] != run_id:
                return cast(Record, self.store.get("run", run_id))
            token["cancel"].set()
            cursors = [*token.get("cursors", []), *([token["cursor"]] if token["cursor"] else [])]
        for cursor in cursors:
            interrupt(cursor)
        # The run's later writes keep this status; its final write replaces it.
        with self.store.transaction():
            run = self.store.get("run", run_id)
            if run["status"] in ("preparing", "running"):
                run["status"] = "canceling"
                self.store.put("run", run_id, run)
        return cast(Record, run)

    def _execute(
        self,
        token: RunToken,
        pending: Record,
        target: str | None,
        partition_selection: Record | None,
        partition_execution: Record | None,
        ancestors: bool,
        reuse: bool = False,
        captured: Record | None = None,
    ) -> None:
        execution = self.planner.start(
            token, pending, target, partition_selection, partition_execution, ancestors, reuse, captured
        )
        if execution is None:
            return
        run, secrets, context = execution.run, execution.secrets, execution.context
        started = time.monotonic()
        staging: Staging | None = None
        try:
            assert context.db is not None
            execution.cursor = context.db.cursor()
            execution.token["cursor"] = execution.cursor
            run["status"] = "running"
            self.journal.persist(run, secrets)
            self.pool.forget_removed(context, execution.nodes)
            # Only runs that calculate values report phases, so ordinary runs show no progress label.
            if execution.value_phase:
                run["phase"] = "values"
            for key, error in execution.validation_errors.items():
                execution.nodes[key]["error"] = error["error"]
            self.nodes.execute_nodes(execution, [k for k in execution.order if k in execution.value_phase])
            self.values.freeze(execution)
            if execution.value_phase:
                run["phase"] = "consumers"
            self.journal.persist(run, secrets)
            if (
                any(execution.nodes[k].get("partitioned") for k in execution.order)
                or (execution.partition_plan.get("source") or {}).get("node") in execution.order
            ):
                controller = self.journal.partitions[run["id"]] = PartitionRun(self, execution)
                controller.execute()
            else:
                self.nodes.execute_nodes(
                    execution, [k for k in execution.order if k not in execution.value_phase]
                )
            outcome = execution_outcome(execution)
            if outcome == "success":
                staging = self._stage_datasets(execution)
            run["status"] = outcome
        except Exception as error:
            run.update(
                failure(redact(str(error), secrets), error_detail(error)),
                status="canceled" if execution.canceled else "failed",
            )
            for state in run["nodes"].values():
                if state["status"] in ("pending", "running"):
                    state["status"] = "canceled" if execution.canceled else "blocked"
        finally:
            execution.token["cursor"] = None
            if execution.cursor:
                # A concurrent interrupt of this closed cursor is ignored.
                with suppress(duckdb.Error, Problem):
                    execution.cursor.close()
            try:
                with self.lock:
                    try:
                        if execution.canceled:
                            run["status"] = "canceled"
                        if staging and self.publisher and run["status"] != "success":
                            self.publisher.abandon(staging, run)
                        run.update(finished=now(), duration=time.monotonic() - started)
                        self.journal.persist(run, secrets)
                        if staging and self.publisher:
                            # The stored record, whose secrets are masked, describes the copies.
                            self.publisher.commit(staging, cast(Record, self.store.get("run", run["id"])))
                    finally:
                        self.active.pop(context.worktree, None)
                        self.journal.partitions.pop(run["id"], None)
            finally:
                self._release_datasets(staging, run)

            # Disk-backed retention runs after releasing the engine-wide admission lock.
            try:
                with context.lock:
                    # Failed and blocked nodes keep no result, only the run that explains them.
                    protected = {dataset.run for dataset in context.datasets.values()}
                    protected.update(context.result_runs.values())
                self.store.prune_runs(
                    context.worktree, context.environment, slack=RETENTION_SLACK, protected=protected
                )
            except Exception:
                logger.exception("Cannot expire old execution history")

    def _stage_datasets(self, execution: Execution) -> Staging | None:
        """Write the new copies of the published datasets a successful run computed."""
        run, phase = execution.run, execution.run.get("phase")

        def announce() -> None:
            run["phase"] = "publishing"
            self.journal.persist(run, execution.secrets)

        try:
            return self.publisher.stage(execution, announce) if self.publisher else None
        except Exception:
            # Readers keep their copies; the results of the run are complete.
            if not execution.canceled:
                logger.exception("Cannot update the published datasets of run %s", run["id"])
            return None
        finally:
            run["phase"] = phase

    def _release_datasets(self, staging: Staging | None, run: Record) -> None:
        if self.publisher is None:
            return
        try:
            if staging:
                self.publisher.release(staging)
            if run["status"] == "success" and self.publisher.feeds(run):
                self.publisher.fill_waiting(run["project"])
        except Exception:
            logger.exception("Cannot finish updating the published datasets of run %s", run["id"])

    def close(self) -> None:
        """Cancel active runs and wait for their workers."""
        with self.lock:
            self.closing = True
            tokens, threads = list(self.active.values()), list(self.threads)
        for token in tokens:
            # A run still being admitted has no record yet; its launch refuses once closing.
            with suppress(Problem):
                self.cancel(token["id"])
        for thread in threads:
            thread.join()
