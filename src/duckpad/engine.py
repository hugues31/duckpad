"""Embedded execution engine: one facade over the execution services, which it wires and
keeps consistent when worktrees, projects, connections or extensions change."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import BinaryIO

import duckdb

from . import connection_probe, project_extensions, storage_listing
from .access import Access
from .catalog import Catalog, redact
from .column_lineage import ColumnLineage
from .data_catalog import DataCatalog
from .datasets import Context
from .execution.aggregates import Measure
from .execution.contexts import ContextPool, automatic_resources
from .execution.drafts import DEFAULT_SAMPLE, DraftPreviews
from .execution.exports import Exports
from .execution.fingerprints import Fingerprints
from .execution.results import Results
from .execution.runs import Runner
from .execution.samples import Sample
from .extensions import MAX_UPLOAD_BYTES, core_catalog, database_config, install, runtime
from .partition_results import PartitionResults
from .projects import Projects
from .shared_descriptions import SharedDescriptions
from .store import Store
from .templates import URI
from .types import Record, RunToken
from .util import Problem


class Engine:
    def __init__(
        self,
        store: Store,
        projects: Projects,
        catalog: Catalog,
        access: Access | None = None,
        *,
        isolated: bool = True,
        enforce_access: bool = True,
    ) -> None:
        if isolated and not enforce_access:
            # Isolated workers only read the local roots of the connections granted to a project.
            raise ValueError("Isolated execution requires enforce_access")
        self.store, self.projects, self.catalog = store, projects, catalog
        self.access = access if access is not None else Access(store)
        self.enforce_access = enforce_access
        # API authorization is independent of the explicitly selected SQL execution mode.
        self.isolated = isolated
        self.lock = threading.RLock()
        # The token of each worktree's active run, admitted by the runner under the lock.
        self.active: dict[str, RunToken] = {}
        self.pool = ContextPool(
            store, projects, catalog, self.access, isolated, self.lock, enforce_access=enforce_access
        )
        self.fingerprints = Fingerprints(projects, catalog, self.pool)
        self.exports = Exports(
            store, projects, catalog, self.pool.connections, self.fingerprints, self.lock, self.active
        )
        self.partitions = PartitionResults(self)
        self.results = Results(store, projects, catalog, self.pool, self.lock, self.active)
        self.results.partitions = self.partitions
        self.runs = Runner(
            store,
            projects,
            catalog,
            self.pool,
            self.exports,
            self.fingerprints,
            self.lock,
            self.active,
        )
        self.drafts = DraftPreviews(store, projects, catalog, self.pool, self.lock, self.active)
        self.drafts.partitions = self.partitions
        self.column_lineage = ColumnLineage(self)
        self.shared_descriptions = SharedDescriptions(self)
        self.data_catalog = DataCatalog(self)
        self.runs.journal.recover()

    def context(self, worktree: str, environment: str, create: bool = False) -> Context:
        return self.pool.get(worktree, environment, create)

    def launch(
        self,
        worktree: str,
        environment: str,
        target: str | None = None,
        entry_point: str = "api",
        *,
        requester: Record | None = None,
        approval: Record | None = None,
        partition_selection: Record | None = None,
        partition_execution: Record | None = None,
        ancestors: bool = False,
        reuse: bool = False,
        guard: Callable[[], Record | None] | None = None,
    ) -> Record:
        return self.runs.launch(
            worktree,
            environment,
            target,
            entry_point,
            requester=requester,
            approval=approval,
            partition_selection=partition_selection,
            partition_execution=partition_execution,
            ancestors=ancestors,
            reuse=reuse,
            guard=guard,
        )

    def scope_variables(
        self, worktree: str, environment: str, target: str | None = None, ancestors: bool = False
    ) -> Record:
        return self.runs.planner.scope_variables(worktree, environment, target, ancestors)

    def cancel(self, run_id: str) -> Record:
        return self.runs.cancel(run_id)

    def statuses(self, worktree: str, environment: str) -> Record:
        return self.results.statuses(worktree, environment)

    def draft_preview(
        self,
        worktree: str,
        environment: str,
        node: str,
        code: str | None = None,
        rows: int | None = DEFAULT_SAMPLE,
        requester: str = "",
    ) -> Record:
        return self.drafts.preview(worktree, environment, node, code, rows, requester)

    def input_columns(
        self, worktree: str, environment: str, node: str, partition_context: Record | None = None
    ) -> Record:
        return self.drafts.input_columns(worktree, environment, node, partition_context)

    def preview(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        limit: int = 100,
        offset: int = 0,
        sample: Sample | None = None,
        partition_context: Record | None = None,
        only: list[str] | None = None,
    ) -> Record:
        return self.results.preview(
            worktree,
            environment,
            node,
            port,
            limit,
            offset,
            sample,
            partition_context,
            only,
        )

    def aggregate(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str,
        group_by: list[str],
        measures: list[Measure],
        filter: str,
        order: list[list[str]],
        limit: int,
        offset: int,
    ) -> Record:
        return self.results.aggregate(
            worktree, environment, node, port, group_by, measures, filter, order, limit, offset
        )

    def statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        return self.results.statistics(worktree, environment, node, port, partition_context)

    def compute_statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        return self.results.compute_statistics(worktree, environment, node, port, partition_context)

    def cancel_statistics(
        self,
        worktree: str,
        environment: str,
        node: str,
        port: str = "result",
        partition_context: Record | None = None,
    ) -> Record:
        return self.results.cancel_statistics(worktree, environment, node, port, partition_context)

    def test_rows(
        self,
        worktree: str,
        environment: str,
        node: str,
        test: str,
        limit: int = 100,
        offset: int = 0,
        partition_context: Record | None = None,
    ) -> Record:
        return self.results.test_rows(worktree, environment, node, test, limit, offset, partition_context)

    def generation_valid(self, worktree: str, environment: str, dataset_id: str) -> bool:
        return self.results.generation_valid(worktree, environment, dataset_id)

    def compile(
        self, worktree: str, environment: str, node: str, *, partition: Record | None = None
    ) -> list[Record]:
        return self.results.compile(worktree, environment, node, partition=partition)

    def export_result(self, worktree: str, environment: str, node: str) -> Record:
        return self.exports.result(worktree, environment, node)

    def open_export(
        self, worktree: str, environment: str, node: str, run: str
    ) -> AbstractContextManager[tuple[BinaryIO, Record]]:
        return self.exports.open(worktree, environment, node, run)

    @contextmanager
    def exclusive(self, project: str | None = None) -> Generator[None, None, None]:
        """Hold a project's repository lock when given, then the engine lock.

        Changes that reset execution state take this pair, always in this order.
        """
        with self.projects.repository(project) if project else nullcontext(), self.lock:
            yield

    def require_idle(self, worktree: str) -> None:
        """Refuse a change that would remove a worktree during its execution."""
        with self.lock:
            if worktree in self.active:
                raise Problem(
                    "Stop the worktree's execution before removing it", 409, {"code": "worktree_running"}
                )

    def discard_worktree(self, worktree: str) -> None:
        """Release every environment context, even after its worktree was removed."""
        with self.lock:
            self.require_idle(worktree)
            self.pool.discard(worktree)

    def reset_project(self, *projects: str) -> None:
        """Close the sessions of these projects, or of none while one of them runs."""
        with self.lock:
            worktrees = {w["id"] for project in projects for w in self.store.worktrees(project)}
            if worktrees & self.active.keys():
                raise Problem("Stop this project's active executions before changing its settings", 409)
            for worktree in worktrees:
                self.pool.discard(worktree)

    def reset_catalog(self) -> None:
        with self.lock:
            if self.active:
                raise Problem("Stop active executions before changing connections", 409)
            for project in self.store.all("project"):
                self.reset_project(project["id"])

    def reset_connection(self, reference: str) -> None:
        """Close the sessions of the projects that may use a connection, so that removing it
        applies at once instead of at their next run."""
        with self.lock:
            self.reset_project(
                *(
                    project["id"]
                    for project in self.store.all("project")
                    if not self.enforce_access
                    or reference in self.access.record(project["id"])["connections"]
                )
            )

    def invalidate(self, worktree: str | None = None) -> None:
        """Mark results of changed definitions stale.

        It takes no repository lock, since catalog changes call it under the engine lock. Project
        changes call it under their repository lock, which publication also holds.
        """
        with self.column_lineage.lock:
            self.column_lineage.cache.clear()
        for context in self.pool.all(worktree):
            if not self.store.get("worktree", context.worktree):
                self.discard_worktree(context.worktree)
                continue
            self.fingerprints.invalidate(context)

    def extension_settings(self) -> dict[str, bool]:
        return self.pool.connections.extension_settings()

    def extension_runtime(self) -> Record:
        version, platform = runtime()
        return {
            "version": version,
            "platform": platform,
            "max_upload_bytes": MAX_UPLOAD_BYTES,
            "imports": list(self.store.get("settings", "offline_extensions", {}).values()),
            "core_extensions": core_catalog(),
        }

    def project_extensions(self, worktree: str) -> Record:
        bundle = self.projects.snapshot(worktree, committed=True)["bundle"]
        if bundle is None:
            raise Problem("Correct the project files in Code before managing extensions", 422)
        declared = project_extensions.declarations(bundle.get("extensions"))
        config = {**database_config(self.store.paths.extensions), **self.extension_settings(), "threads": 1}
        imports = self.store.get("settings", "offline_extensions", {})
        with duckdb.connect(config=config) as db:
            available = project_extensions.installed(db)
        entries = []
        for name, item in sorted(declared.items()):
            result = project_extensions.resolve(
                {"name": name, **item},
                imports,
                available,
                config["allow_unsigned_extensions"],
                self.store.paths.extensions,
            )
            entries.append({"name": name, **item, **{k: v for k, v in result.items() if k != "sql"}})
        version, platform = runtime()
        return {
            "version": version,
            "platform": platform,
            "requirements": entries,
            "core_extensions": core_catalog(),
        }

    def test_connection(self, data: Record, environment: str) -> Record:
        """Run a connection's setup for one environment, as edited and saved or not, in a child process."""
        captured, secrets = self.catalog.capture_draft(data, environment)
        self.pool.connections.validate_roots(captured)
        imports = self.store.get("settings", "offline_extensions", {})
        return connection_probe.run(self.pool.connections.probe_config(), captured, imports, secrets)

    def connection_objects(
        self, worktree: str, reference: str, environment: str, table: tuple[str, str] | None = None
    ) -> Record:
        """The schemas and tables of a database connection granted to the worktree's project."""
        captured, secrets = self.pool.connections.capture(worktree, [reference], environment)
        self.pool.connections.validate_roots(captured, self.projects.get(worktree)["project"])
        connection = captured[reference]
        if connection["definition"].get("family") != "database":
            raise Problem(f"Connection {reference} is not a database", 422)
        imports = self.store.get("settings", "offline_extensions", {})
        try:
            # A new attachment lists the tables created since a session attached the database:
            # attached catalogs, such as PostgreSQL's, are cached.
            result = connection_probe.run(
                self.pool.connections.probe_config(),
                captured,
                imports,
                secrets,
                table=table,
                include_comments=True,
                include_columns=(table is None),
            )
        except Problem:
            # A database file that a session attached is locked: list the session's attachment.
            listed = self._session_objects(
                worktree,
                environment,
                connection["alias"],
                table,
                include_comments=True,
                include_columns=(table is None),
            )
            if listed is None:
                raise
            result = listed
        comments = result.pop("_comments", None)
        columns_map = result.pop("_columns", None)
        if table is None:
            columns_by_table = {
                (schema_name, table_name): cols
                for schema_name, tables_map in (columns_map or {}).items()
                for table_name, cols in tables_map.items()
            }
            self.store.save_catalog_database_schema(
                reference,
                environment,
                result.get("tables", []),
                columns_by_table,
                truncated=bool(result.get("truncated")),
            )
        elif result.get("columns"):
            self.store.save_catalog_resource_columns(
                reference,
                environment,
                "table",
                table[0],
                table[1],
                result["columns"],
            )
        if comments is not None:
            if table is not None:
                self.store.replace_table_database_comments(
                    reference,
                    environment,
                    table[0],
                    table[1],
                    comments.get("table", ""),
                    comments.get("columns", {}),
                )
            else:
                comments_by_table = {
                    (schema_name, table_name): entry
                    for schema_name, tables_map in comments.items()
                    for table_name, entry in tables_map.items()
                }
                listed_tables = (
                    [(item["schema"], item["name"]) for item in result.get("tables", [])]
                    if result.get("truncated")
                    else None
                )
                self.store.replace_database_comments(
                    reference, environment, comments_by_table, tables=listed_tables
                )
        return result

    def connection_files(
        self, worktree: str, reference: str, environment: str, path: str = "", prefix: str = ""
    ) -> Record:
        """One level of folders and files below the root of a storage connection granted to the project."""
        captured, secrets = self.pool.connections.capture(worktree, [reference], environment)
        connection = captured[reference]
        if connection["definition"].get("family") != "storage":
            raise Problem(f"Connection {reference} is not a file storage location", 422)
        root = connection["values"].get("root")
        if self.isolated and isinstance(root, str) and root and not URI.match(root):
            # The folders an isolated run may open: never instance metadata or another project.
            project = self.projects.get(worktree)["project"]
            self.access.validate_local_root(
                Path(root).expanduser().resolve(), self.store.paths.resources(project)
            )
        try:
            return storage_listing.level(connection, path, prefix)
        except Problem as error:
            raise Problem(redact(str(error), secrets), error.status) from None

    def _session_objects(
        self,
        worktree: str,
        environment: str,
        alias: str,
        table: tuple[str, str] | None = None,
        *,
        include_comments: bool = False,
        include_columns: bool = False,
    ) -> Record | None:
        """The schemas and tables of a session's attachment, if a session attached the database."""
        context = self.pool.find(worktree, environment)
        if context is None or context.db is None or getattr(context.db, "closed", False):
            return None
        cursor = context.db.cursor()
        try:
            if not connection_probe.attached(cursor, alias):
                return None
            return (
                connection_probe.table_sample(cursor, alias, *table, include_comments=include_comments)
                if table
                else connection_probe.objects(
                    cursor, alias, include_comments=include_comments, include_columns=include_columns
                )
            )
        except (duckdb.Error, Problem):
            return None
        finally:
            cursor.close()

    def session_objects_for_environment(
        self,
        environment: str,
        alias: str,
        *,
        include_comments: bool = False,
        include_columns: bool = False,
    ) -> Record | None:
        """Fallback for catalog refresh when an open session already holds a lock on a DuckDB file."""
        for context in self.pool.all():
            if context.environment != environment:
                continue
            listed = self._session_objects(
                context.worktree,
                environment,
                alias,
                include_comments=include_comments,
                include_columns=include_columns,
            )
            if listed is not None:
                return listed
        return None

    def check_project_extension(self, worktree: str, name: str, source: str) -> Record:
        self.projects.get(worktree)
        project_extensions.declarations({name: {"source": source, "enabled": True}})
        config = {**database_config(self.store.paths.extensions), **self.extension_settings()}
        project_extensions.check(
            config, [{"name": name, "source": source}], self.store.get("settings", "offline_extensions", {})
        )
        return {"status": "ready"}

    def import_extension(self, filename: str | None, source: str, stream: BinaryIO) -> Record:
        with self.exclusive():
            if self.active:
                raise Problem("Stop active executions before importing extensions", 409)
            entry = install(
                self.store.paths.extensions,
                filename,
                source,
                stream,
                self.extension_settings()["allow_unsigned_extensions"],
                self.reset_catalog,
            )
            installed = self.store.get("settings", "offline_extensions", {})
            installed[entry["name"]] = entry
            self.store.put("settings", "offline_extensions", installed)
            return self.extension_runtime()

    def configure_extensions(self, allow_unsigned: bool) -> dict[str, bool]:
        with self.exclusive():
            if self.extension_settings()["allow_unsigned_extensions"] == allow_unsigned:
                return self.extension_settings()
            if self.active:
                raise Problem("Stop active executions before changing extension settings", 409)
            # Loaded native code cannot be unloaded from a live DuckDB instance.
            self.reset_catalog()
            self.store.put("settings", "allow_unsigned_extensions", allow_unsigned)
            return self.extension_settings()

    def sql_resources(self) -> Record:
        return {**self.pool.sql_resources(), "automatic": automatic_resources()}

    def configure_sql_resources(self, resources: Record) -> Record:
        """Save the resources of SQL sessions; each session restarts with them at its next run."""
        self.store.put("settings", "sql_resources", resources)
        return self.sql_resources()

    def close(self) -> None:
        """Cancel active runs, wait for their workers, then close every context."""
        try:
            self.runs.close()
        finally:
            self.pool.close()
