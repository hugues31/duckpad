"""The copies behind published datasets: one immutable DuckDB file each, and the workers reading them.

The SQL worker holding a result writes the shown columns to a file of its own directory. The API
process then copies that file to `published/<project>/`, which no execution worker can reach. A
reading session is a separate worker that opens only the copies of one project.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Generator, Iterable
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import BinaryIO

import duckdb

from .artifacts import open_regular
from .datasets import Context
from .execution.contexts import resource_config
from .execution.samples import LINEAGE_TIMEOUT, READ_TIMEOUT, reading
from .paths import InstancePaths
from .sandbox import Database
from .types import Record, SQLCursor
from .util import Problem, clean, literal, qi, uid

logger = logging.getLogger(__name__)
# The only table of a copy.
TABLE = "data"
COPY_CHUNK = 1024 * 1024
# A reading session stops once nobody has read a copy of its project for this long.
IDLE_SECONDS = 300.0
EXPORT_FORMATS = {"csv": "FORMAT CSV, HEADER", "parquet": "FORMAT PARQUET"}


class MissingCopy(Exception):
    """The file of a copy is gone: a newer copy replaced it, or someone deleted it."""


def projection(columns: Iterable[Record], stored: Record, *, renamed: bool = False) -> str:
    """The columns to read, by the name their relation stores; `renamed` gives the public names."""
    names = [(stored.get(c["name"], c["name"]), c["name"]) for c in columns]
    return ", ".join(qi(source) + (f" AS {qi(name)}" if renamed else "") for source, name in names)


def write_copy(
    cursor: SQLCursor, relation: str, columns: list[Record], stored: Record, destination: Path
) -> None:
    """Write columns of a relation to a new DuckDB file, which keeps their types and row order.

    Only those columns are ever written. Row order is the one of the relation, which DuckDB
    preserves, so a page of rows is a range of identifiers.
    """
    alias = qi(uid("publish_"))
    cursor.execute(f"ATTACH {literal(str(destination))} AS {alias}")
    try:
        cursor.execute(
            f"CREATE TABLE {alias}.main.{qi(TABLE)} AS SELECT {projection(columns, stored)} FROM {relation}"
        )
    except BaseException:
        # An interrupted statement can also interrupt this one; the worker drops the file then.
        with suppress(duckdb.Error, Problem):
            cursor.execute(f"DETACH {alias}")
        raise
    # Detaching writes the whole database to its file: nothing stays in a write-ahead log.
    cursor.execute(f"DETACH {alias}")


def remove_database(path: Path) -> None:
    for file in (path, path.with_name(path.name + ".wal")):
        with suppress(OSError):
            file.unlink(missing_ok=True)


class ReadingSession:
    """The SQL worker reading the copies of one project, started by the first reader."""

    def __init__(self, directory: Path, start: Callable[[Path], Database]) -> None:
        self.directory, self.start = directory, start
        self.lock = threading.RLock()
        self.context: Context | None = None
        self.attached: set[str] = set()
        self.readers: Counter[str] = Counter()
        # Replaced copies that someone still reads: their last reader deletes them.
        self.retired: set[str] = set()
        self.idle: threading.Timer | None = None

    def path(self, copy: str) -> Path:
        return self.directory / f"{copy}.duckdb"

    def hold(self, copy: str) -> Path:
        """Keep the file of a copy until `leave`, without opening it."""
        with self.lock:
            if not self.path(copy).is_file():
                raise MissingCopy(copy)
            self.readers[copy] += 1
            return self.path(copy)

    def enter(self, copy: str) -> Context:
        with self.lock:
            if not self.path(copy).is_file():
                raise MissingCopy(copy)
            if self.context is None or getattr(self.context.db, "closed", True):
                self.attached.clear()
                self.context = Context("", "", db=self.start(self.directory))
            if copy not in self.attached:
                self._execute(f"ATTACH {literal(str(self.path(copy)))} AS {qi(copy)} (READ_ONLY)")
                self.attached.add(copy)
            self.readers[copy] += 1
            if self.idle:
                self.idle.cancel()
                self.idle = None
            return self.context

    def leave(self, copy: str) -> None:
        with self.lock:
            self.readers[copy] -= 1
            if not self.readers[copy]:
                del self.readers[copy]
                if copy in self.retired:
                    self.retired.discard(copy)
                    self._delete(copy)
            if not self.readers and self.context is not None:
                self.idle = threading.Timer(IDLE_SECONDS, self._expire)
                self.idle.daemon = True
                self.idle.start()

    def retire(self, copy: str) -> None:
        """Delete a replaced copy, once those reading it are done."""
        with self.lock:
            if self.readers.get(copy):
                self.retired.add(copy)
            else:
                self._delete(copy)

    def _delete(self, copy: str) -> None:
        if copy in self.attached:
            self.attached.discard(copy)
            # A stopped worker has nothing attached any more.
            with suppress(duckdb.Error, Problem):
                self._execute(f"DETACH {qi(copy)}")
        remove_database(self.path(copy))

    def _execute(self, statement: str) -> None:
        assert self.context is not None and self.context.db is not None
        cursor = self.context.db.cursor()
        try:
            cursor.execute(statement)
        finally:
            cursor.close()

    def _expire(self) -> None:
        with self.lock:
            if not self.readers:
                self.close()

    def close(self) -> None:
        with self.lock:
            if self.idle:
                self.idle.cancel()
                self.idle = None
            context, self.context = self.context, None
            self.attached.clear()
            if context is not None and context.db is not None:
                context.db.close()


class PublishedCopies:
    def __init__(self, paths: InstancePaths, *, isolated: bool, resources: Callable[[], Record]) -> None:
        self.paths, self.isolated, self.resources = paths, isolated, resources
        self.lock = threading.Lock()
        self.sessions: dict[str, ReadingSession] = {}

    def _temporary(self, project: str) -> Path:
        directory = self.paths.published_project(project) / ".temporary"
        for path in (self.paths.published, directory.parent, directory):
            path.mkdir(mode=0o700, exist_ok=True)
        return directory

    def _start(self, directory: Path) -> Database:
        temporary = self._temporary(directory.name)
        self.paths.extensions.mkdir(exist_ok=True)
        return Database(
            {
                "isolated": self.isolated,
                "extensions": str(self.paths.extensions),
                "read_paths": [str(directory)],
                "write_paths": [str(temporary)],
                "temporary": str(temporary),
                "remote_paths": [],
                "resources": resource_config(self.resources()),
            }
        )

    def session(self, project: str) -> ReadingSession:
        with self.lock:
            session = self.sessions.get(project)
            if session is None:
                session = ReadingSession(self.paths.published_project(project), self._start)
                self.sessions[project] = session
            return session

    def exists(self, project: str, copy: Record) -> bool:
        return self.session(project).path(copy["id"]).is_file()

    @contextmanager
    def reading(
        self, project: str, copy: str, timeout: float = READ_TIMEOUT
    ) -> Generator[tuple[SQLCursor, str], None, None]:
        """A cursor and the relation of a copy, which stays readable until the block ends."""
        session = self.session(project)
        context = session.enter(copy)
        try:
            with reading(context, (), timeout) as cursor:
                yield cursor, f"{qi(copy)}.main.{qi(TABLE)}"
        finally:
            session.leave(copy)

    @contextmanager
    def holding(self, copies: Iterable[tuple[str, str]]) -> Generator[list[Path], None, None]:
        """The files of several copies, each given with its project, kept until the block ends."""
        with ExitStack() as held:
            paths = []
            for project, copy in copies:
                session = self.session(project)
                paths.append(session.hold(copy))
                held.callback(session.leave, copy)
            yield paths

    def rows(
        self, project: str, copy: Record, columns: list[Record], offset: int, limit: int
    ) -> list[Record]:
        with self.reading(project, copy["id"]) as (cursor, relation):
            rows = cursor.execute(
                f"SELECT rowid, {projection(columns, copy['stored'])} FROM {relation} "
                f"WHERE rowid >= {int(offset)} AND rowid < {int(offset) + int(limit)} ORDER BY rowid"
            ).fetchall()
        return [{"id": row[0], "values": clean(row[1:])} for row in rows]

    def adopt(self, project: str, source: Path) -> Record:
        """Copy a file a worker wrote to the project's private directory; returns its name and size.

        The worker can still open its own file: readers only get bytes it cannot change any more.
        """
        identity = uid("copy_")
        partial = self._temporary(project) / f"{identity}.partial"
        destination = self.paths.published_project(project) / f"{identity}.duckdb"
        try:
            descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open_regular(source) as stream, os.fdopen(descriptor, "wb") as output:
                shutil.copyfileobj(stream, output, COPY_CHUNK)
                output.flush()
                os.fsync(output.fileno())
                size = output.tell()
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)
        return {"id": identity, "size": size}

    def project(self, project: str, copy: Record, columns: list[Record]) -> Record:
        """A new copy with only some columns of an existing one."""
        temporary = self._temporary(project) / f"{uid('publish_')}.duckdb"
        try:
            with self.reading(project, copy["id"], LINEAGE_TIMEOUT) as (cursor, relation):
                write_copy(cursor, relation, columns, copy["stored"], temporary)
            return self.adopt(project, temporary)
        finally:
            remove_database(temporary)

    @contextmanager
    def export(
        self, project: str, copy: Record, columns: list[Record], format: str
    ) -> Generator[BinaryIO, None, None]:
        """The rows of a copy as a file, deleted once it has been sent."""
        temporary = self._temporary(project) / f"{uid('export_')}.{format}"
        try:
            with self.reading(project, copy["id"], LINEAGE_TIMEOUT) as (cursor, relation):
                cursor.execute(
                    f"COPY (SELECT {projection(columns, copy['stored'], renamed=True)} FROM {relation}) "
                    f"TO {literal(str(temporary))} ({EXPORT_FORMATS[format]})"
                )
            with open_regular(temporary) as stream:
                yield stream
        finally:
            temporary.unlink(missing_ok=True)

    def retire(self, project: str, copy: Record | None) -> None:
        if copy:
            self.session(project).retire(copy["id"])

    def discard(self, project: str) -> None:
        """Stop reading a deleted project; the caller removes its directory."""
        with self.lock:
            session = self.sessions.pop(project, None)
        if session:
            session.close()

    def clean(self, current: dict[str, set[str]]) -> None:
        """Delete what a stopped server left behind: replaced copies and unfinished files."""
        if not self.paths.published.is_dir():
            return
        for directory in self.paths.published.iterdir():
            if not directory.is_dir() or directory.is_symlink():
                continue
            if directory.name not in current:
                shutil.rmtree(directory, ignore_errors=True)
                continue
            shutil.rmtree(directory / ".temporary", ignore_errors=True)
            for file in directory.glob("copy_*.duckdb*"):
                if file.name.split(".")[0] not in current[directory.name]:
                    file.unlink(missing_ok=True)

    def close(self) -> None:
        with self.lock:
            sessions, self.sessions = list(self.sessions.values()), {}
        for session in sessions:
            session.close()
