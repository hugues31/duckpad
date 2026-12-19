"""Small serialization and SQL helpers shared by the services."""

from __future__ import annotations

import hashlib
import json
import math
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any


class Problem(Exception):
    """An expected failure reported to API clients with an HTTP status and optional detail."""

    def __init__(self, message: str, status: int = 400, detail: Any = None) -> None:
        super().__init__(message)
        self.status, self.detail = status, detail


def error_detail(error: BaseException) -> dict[str, Any] | None:
    """The stable code of an error with its parameters, which clients act on and translate."""
    detail = error.detail if isinstance(error, Problem) else None
    return detail if isinstance(detail, dict) and isinstance(detail.get("code"), str) else None


def failure(message: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
    """An error as run, node and partition records keep it: the English text, and its code with
    parameters (`error_detail`, null without one), so that the interface can translate it."""
    return {"error": message, "error_detail": detail}


SECURE_COOKIES = "DUCKPAD_SECURE_COOKIES"
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"", "0", "false", "no", "off"})


def environment_flag(name: str) -> bool:
    """A boolean environment variable, read strictly: a misspelled value must not disable a protection."""
    value = os.environ.get(name, "").strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise Problem(f"{name} must be 1 or 0 (true or false, yes or no, on or off are also accepted)")


def uid(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:16]


def timestamp(instant: datetime) -> str:
    """The text of an instant: ISO 8601 in UTC with microseconds, so always as wide.

    Every timestamp Duckpad stores or returns has this form: comparing their text, as SQL
    queries and run cursors do, compares the instants.
    """
    return instant.astimezone(UTC).isoformat(timespec="microseconds")


def now() -> str:
    return timestamp(datetime.now(UTC))


def from_now(seconds: float) -> str:
    """The instant `seconds` after the current one, or before it when negative."""
    return timestamp(datetime.now(UTC) + timedelta(seconds=seconds))


def json_default(value: object) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def dumps(value: object) -> str:
    return json.dumps(value, default=json_default, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


JSON_SCALARS = frozenset({str, bool, type(None)})
# JavaScript reads every JSON number as a double: beyond this magnitude, integers lose digits.
MAX_SAFE_INTEGER = 2**53 - 1


def clean(value: Any) -> Any:
    """Convert a value to JSON data that every client reads back exactly.

    Non-finite floats become readable text. Like DECIMAL values, integers beyond ±(2^53 - 1)
    become their digits: a browser would round them to the nearest double.
    """
    return _converted(value, MAX_SAFE_INTEGER)


def jsonable(value: Any) -> Any:
    """Convert a value to JSON data, keeping integers of any size as numbers.

    Python reads them back exactly: the messages between Duckpad's processes and the state it
    stores keep a large integer's type, so that it still binds as one. Row values sent to clients
    go through `clean`.
    """
    return _converted(value, None)


def _converted(value: Any, limit: int | None) -> Any:
    kind = type(value)
    # A page of a wide result holds a hundred thousand scalars that JSON represents as they are.
    if kind in JSON_SCALARS or (kind is float and math.isfinite(value)):
        return value
    if kind is int:
        return value if limit is None or -limit <= value <= limit else str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_converted(x, limit) for x in value]
    if isinstance(value, dict):
        return {str(k): _converted(v, limit) for k, v in value.items()}
    if isinstance(value, (str, int, float)):
        # A subclass becomes the plain value JSON reads back.
        return _converted(json.loads(json.dumps(value)), limit)
    return json_default(value)


def digest(value: object) -> str:
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def idempotency_key(key: str) -> str:
    """How an idempotency key or webhook delivery identifier is stored: its hash, never itself."""
    return hashlib.sha256(key.encode()).hexdigest()


def request_hash(body: object) -> str:
    """What tells a retry with the same idempotency key from a different request; the order of
    object properties does not count.
    """
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        temporary.write_bytes(content.encode("utf-8"))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def qi(value: object) -> str:
    """Quote a SQL identifier."""
    return '"' + str(value).replace('"', '""') + '"'


def literal(value: object) -> str:
    """Render a Python scalar as a SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, float) and not math.isfinite(value):
            raise Problem("Non-finite SQL parameter")
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def inside(root: Path, relative: str) -> Path:
    """Resolve a relative path, refusing any path that escapes the root."""
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise Problem("Path must stay inside the project")
    return path
