"""JSON-only RPC to a project-scoped SQL process; never deserialize worker code."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import sysconfig
import threading
import time
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import Any

import duckdb
from filelock import FileLock

from .types import Record
from .util import Problem, jsonable, uid

# How long a new worker may take to load extensions and set up its connections.
START_TIMEOUT = 300.0
# How often a call that can be canceled checks for it.
CANCEL_POLL = 0.1
# libpq waits forever for an unreachable PostgreSQL server unless a connection sets its own limit.
# The postgres extension tries a first connection twice, so a silent server fails after 30 s.
POSTGRES_CONNECT_TIMEOUT = "15"


def python_timeout() -> float | None:
    """The operator's deadline for each Python worker call; unset or blank means none."""
    configured = os.environ.get("DUCKPAD_PYTHON_TIMEOUT_SECONDS", "").strip()
    if not configured:
        return None
    with suppress(ValueError):
        if 0 < (seconds := float(configured)) <= threading.TIMEOUT_MAX:
            return seconds
    raise Problem("DUCKPAD_PYTHON_TIMEOUT_SECONDS must be a positive number of seconds", 500)


def remove_spill(directory: str | Path | None, pid: int) -> None:
    """Delete the files a stopped DuckDB process spilled: a worker never shuts down cleanly,
    and DuckDB deletes them only when another process of the same directory spills."""
    if directory:
        for path in Path(directory).glob(f"duckdb_temp_{pid}_*"):
            path.unlink(missing_ok=True)


class Database:
    def __init__(self, policy: Record, canceled: threading.Event | None = None) -> None:
        """Start a worker; setting `canceled`, as stopping a run does, stops it while it starts."""
        environment = {
            key: value
            for key, value in os.environ.items()
            if key
            in (
                "PATH",
                "LANG",
                "LC_ALL",
                "LD_LIBRARY_PATH",
                "SYSTEMROOT",
                "WINDIR",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
            )
        }
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PGCONNECT_TIMEOUT"] = os.environ.get("PGCONNECT_TIMEOUT", POSTGRES_CONNECT_TIMEOUT)
        lease = policy.pop("lease", None)
        self.temporary = policy.get("temporary")
        self.lease = FileLock(lease + "." + uid(), thread_local=False) if lease else None
        if self.lease:
            self.lease.acquire()

        try:
            self.process = subprocess.Popen(
                [
                    policy.pop("interpreter", sys.executable),
                    "-I",
                    "-S",
                    policy.pop("worker", str(Path(__file__).with_name("worker_bootstrap.py"))),
                    policy.pop("site_packages", sysconfig.get_path("purelib")),
                ],
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except BaseException:
            if self.lease:
                self.lease.release()
            raise
        self.socket = Pipe(self.process.stdin)
        assert self.process.stdout is not None
        assert self.process.stderr is not None
        self.stream = self.process.stdout
        self._diagnostics = deque(maxlen=64)
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()
        self.lock = threading.Lock()
        self.pending: dict[int, queue.Queue[Record]] = {}
        self.serial = 0
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            started = self.call("initialize", policy=policy, deadline=START_TIMEOUT, canceled=canceled)
        except Exception as error:
            self.close()
            if isinstance(error, Problem) and error.status == 409:
                raise
            # A missed deadline explains itself; the worker's output may only show where it waited.
            detail = str(error) if isinstance(error, Problem) else self.diagnostics or str(error)
            raise Problem("Cannot initialize execution worker: " + detail, 503) from None
        # The connections whose setup failed, with their errors.
        self.failed: dict[str, str] = started["failed"]

    def _drain(self) -> None:
        assert self.process.stderr is not None
        stream = self.process.stderr
        for chunk in iter(lambda: stream.read(1024), b""):
            self._diagnostics.append(chunk.decode(errors="replace"))

    @property
    def diagnostics(self) -> str:
        return "".join(getattr(self, "_diagnostics", []))

    def _read(self) -> None:
        try:
            for line in self.stream:
                response = json.loads(line)
                with self.lock:
                    target = self.pending.get(response["id"])
                if target:
                    target.put(response)
        except OSError:
            # Termination can reset the transport instead of producing a clean EOF.
            pass
        finally:
            with suppress(subprocess.TimeoutExpired, AttributeError):
                self.process.wait(timeout=1)
            self._stopped()

    def _stopped(self) -> None:
        drain = getattr(self, "drain", None)
        if drain is not None and self.process.poll() is not None:
            drain.join(timeout=1)
        with self.lock:
            self.closed = True
            for target in self.pending.values():
                message = "The execution worker stopped"
                process = getattr(self, "process", None)
                if process is not None:
                    code = process.poll()
                    if code == -4 or code == 0xC000001D:
                        message += ": a native dependency is incompatible with the server CPU; use a compatible wheel (for Polars, polars[rtcompat])"
                    elif code is not None:
                        message += f" (exit {code}); the worker may have crashed, exhausted memory or been canceled. Run again to recompute this context."
                diagnostics = self.diagnostics
                if diagnostics:
                    message += "\n" + diagnostics[-8000:]
                target.put({"error": message, "type": "Error"})

    def call(
        self,
        operation: str,
        *,
        deadline: float | None = None,
        canceled: threading.Event | None = None,
        **arguments: Any,
    ) -> Any:
        """Send one operation and wait for its answer.

        A call the worker already started cannot be abandoned safely: missing its `deadline`,
        or `canceled` being set, stops the worker.
        """
        # Validate before sending.
        timeout = python_timeout() if operation == "python" else deadline
        target: queue.Queue[Record] = queue.Queue()
        identity = None
        try:
            with self.lock:
                if self.closed:
                    raise Problem("The execution worker is unavailable", 503)
                self.serial += 1
                identity = self.serial
                self.pending[identity] = target
                self.socket.sendall(
                    (
                        json.dumps(jsonable({"id": identity, "operation": operation, **arguments})) + "\n"
                    ).encode()
                )
            try:
                result = self._answer(target, timeout, canceled)
            except queue.Empty:
                self.stop_worker()
                if operation != "python":
                    raise Problem(
                        f"The execution worker did not answer within {timeout:g} seconds. A connection "
                        "or an extension download may not respond: check the project's connections.",
                        503,
                    ) from None
                raise Problem(
                    "Python execution timed out; external writes may have completed. The next run will recompute this context.",
                    503,
                ) from None
            if "error" in result:
                error_type = getattr(duckdb, result.get("type", "Error"), duckdb.Error)
                if not isinstance(error_type, type) or not issubclass(error_type, duckdb.Error):
                    error_type = duckdb.Error
                raise error_type(result["error"])
            return result.get("value")
        except OSError:
            # A concurrent close may win before the reader marks the worker stopped.
            self._stopped()
            raise Problem("The execution worker is unavailable", 503) from None
        finally:
            if identity is not None:
                with self.lock:
                    self.pending.pop(identity, None)

    def _answer(
        self, target: queue.Queue[Record], timeout: float | None, canceled: threading.Event | None
    ) -> Record:
        if canceled is None:
            return target.get(timeout=timeout)
        end = None if timeout is None else time.monotonic() + timeout
        while not canceled.is_set():
            remaining = CANCEL_POLL if end is None else min(CANCEL_POLL, end - time.monotonic())
            if remaining <= 0:
                raise queue.Empty
            with suppress(queue.Empty):
                return target.get(timeout=remaining)
        self.stop_worker()
        raise Problem("Execution canceled", 409)

    def execute(self, query, parameters=None):
        if self.closed:
            raise duckdb.ConnectionException("Connection already closed")
        if not hasattr(self, "default_cursor"):
            self.default_cursor = self.cursor()
        return self.default_cursor.execute(query, parameters)

    def retire(self) -> None:
        """Stop a worker that cannot be trusted with more queries; later calls fail at once."""
        self.stop_worker()
        self._stopped()

    def stop_worker(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def cursor(self) -> Cursor:
        return Cursor(self, self.call("cursor"))

    def close(self) -> None:
        if self.socket.fileno() == -1:
            # Already released, for example after its results failed to move to a new worker.
            return
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        remove_spill(self.temporary, self.process.pid)
        assert self.process.stderr is not None
        self.drain.join(timeout=5)
        self.process.stderr.close()
        self.socket.close()
        self.reader.join(timeout=5)
        self.stream.close()
        if self.lease:
            self.lease.release()
            Path(self.lease.lock_file).unlink(missing_ok=True)


class Pipe:
    def __init__(self, stream):
        self.stream = stream

    def sendall(self, data):
        self.stream.write(data)
        self.stream.flush()

    def fileno(self):
        return -1 if self.stream.closed else self.stream.fileno()

    def close(self):
        # A send that raced the worker's termination leaves its bytes buffered: closing
        # flushes them again and fails, but still releases the descriptor.
        with suppress(BrokenPipeError):
            self.stream.close()


class Cursor:
    def __init__(self, database: Database, identity: str) -> None:
        self.database, self.identity = database, identity
        self.description = None
        self.python_active = threading.Event()

    def __enter__(self) -> Cursor:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def execute(self, query: str, parameters: Any = None) -> Cursor:
        self.description = self.database.call(
            "execute", cursor=self.identity, query=query, parameters=parameters
        )
        return self

    def fetchmany(self, size: int = 1000) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self.database.call("fetchmany", cursor=self.identity, size=size)]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self.database.call("fetchall", cursor=self.identity)]

    def fetchone(self) -> tuple[Any, ...] | None:
        row = self.database.call("fetchone", cursor=self.identity)
        return tuple(row) if row is not None else None

    def python(self, payload):
        self.python_active.set()
        try:
            result = self.database.call("python", cursor=self.identity, payload=payload)
        finally:
            self.python_active.clear()
        if isinstance(result, dict) and result.get("restart"):
            self.database.retire()
        return result

    def setup(self, captured, offline):
        self.database.call("setup", cursor=self.identity, captured=captured, offline=offline)

    def interrupt(self) -> None:
        if self.python_active.is_set():
            # DuckDB may stop cooperatively; arbitrary Python has a short grace period.
            def terminate() -> None:
                if self.python_active.is_set():
                    self.database.stop_worker()

            timer = threading.Timer(0.5, terminate)
            timer.daemon = True
            timer.start()
        if not self.database.closed:
            try:
                self.database.call("interrupt", cursor=self.identity)
            except (duckdb.Error, Problem):
                if not self.database.closed:
                    raise

    def close(self) -> None:
        if not self.database.closed:
            self.database.call("close", cursor=self.identity)
