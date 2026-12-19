"""Small Python authoring API. This module requires only DuckDB and the standard library."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Literal, get_args, get_origin, get_type_hints

from duckdb import DuckDBPyConnection
from duckdb import DuckDBPyRelation as Relation

# The SDK versions this server runs: a project manifest declares the one its code was written for
# as `tool.duckpad.sdk-contract`, and new projects declare the newest. Only the server reads them.
MIN_SDK_CONTRACT = 1
SDK_CONTRACT = 1

__all__ = [
    "Color",
    "Column",
    "Connection",
    "Date",
    "Destination",
    "File",
    "Icon",
    "Node",
    "Outputs",
    "Partition",
    "Relation",
    "SchemaName",
    "TableName",
    "param",
]


class Column(str):
    """A column name bound to a tabular input."""


class Connection(str):
    """An authorized connection identifier."""


class File(str):
    """An authorized input file."""


class Destination(str):
    """An authorized output file."""


class SchemaName(str):
    """A database schema name."""


class TableName(str):
    """A database table name."""


Date = date
_MISSING = object()

# The icons and colors a node can declare, as `class Split(dp.Node, icon="split", color="purple")`.
# The interface draws them (frontend/src/nodeIcons.ts and nodeAppearance.ts), listed in the same order.
Icon = Literal[
    "table",
    "database",
    "file",
    "spreadsheet",
    "json",
    "import",
    "export",
    "download",
    "upload",
    "folder",
    "cloud",
    "api",
    "filter",
    "sort",
    "sample",
    "deduplicate",
    "columns",
    "rename",
    "convert",
    "clean",
    "replace",
    "fill",
    "split",
    "unnest",
    "search",
    "text",
    "number",
    "date",
    "time",
    "regex",
    "key",
    "join",
    "inner-join",
    "left-join",
    "right-join",
    "full-join",
    "anti-join",
    "union",
    "aggregate",
    "group",
    "count",
    "formula",
    "variable",
    "calculator",
    "percent",
    "compare",
    "window",
    "pivot",
    "unpivot",
    "sql",
    "python",
    "test",
    "check",
    "warning",
    "shield",
    "mask",
    "chart-bar",
    "chart-line",
    "chart-pie",
    "chart-scatter",
    "trend",
    "gauge",
    "target",
    "brain",
    "network",
    "map",
    "history",
    "schedule",
    "refresh",
    "layers",
    "house",
    "building",
    "factory",
    "store",
    "warehouse",
    "bank",
    "euro",
    "dollar",
    "coins",
    "wallet",
    "receipt",
    "cart",
    "computer",
    "phone",
    "hard-drive",
    "server",
    "cpu",
    "sensor",
    "thermometer",
    "antenna",
    "plug",
    "energy",
    "user",
    "users",
    "briefcase",
    "handshake",
    "mail",
    "bell",
    "package",
    "truck",
    "plane",
    "ship",
    "leaf",
    "health",
    "book",
    "settings",
    "rocket",
    "flag",
    "star",
    "tag",
    "globe",
    "lock",
]
Color = Literal["red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "gray"]


@dataclass
class _Parameter:
    """What `dp.param` leaves on the class until each instance receives its value."""

    default: object = _MISSING
    metadata: dict[str, Any] = field(default_factory=dict)


def param(
    *,
    default: Any = _MISSING,
    label: str | None = None,
    description: str | None = None,
    ge: float | None = None,
    gt: float | None = None,
    le: float | None = None,
    lt: float | None = None,
    input: str | None = None,
    connection: str | None = None,
    schema: str | None = None,
    choices: list[str] | None = None,
) -> Any:
    """Describe a node parameter: `minimum: int = dp.param(default=100, ge=0)`.

    Duckpad reads these keywords from the code without running it, so each one is a literal;
    None leaves one out. `default` is the value of an instance that sets none; `label` and
    `description` present the field; `ge`, `gt`, `le` and `lt` bound a number; `choices` lists
    the texts a `str` accepts; `input` names the `run` input whose columns a `dp.Column` lists;
    `connection` names the `dp.Connection` parameter a `dp.File`, `dp.Destination` or
    `dp.SchemaName` uses; `schema` names the `dp.SchemaName` whose tables a `dp.TableName` lists.

    The result is typed `Any`, like a dataclass field, so the annotation types the attribute.
    """
    metadata = {
        "label": label,
        "description": description,
        "ge": ge,
        "gt": gt,
        "le": le,
        "lt": lt,
        "input": input,
        "connection": connection,
        "schema": schema,
        "choices": choices,
    }
    return _Parameter(default, {key: value for key, value in metadata.items() if value is not None})


def validate_value(name: str, annotation: Any, value: Any, metadata: Mapping[str, Any]) -> Any:
    choices = get_args(annotation) if get_origin(annotation) is Literal else metadata.get("choices")
    if choices is not None:
        valid = value in choices and all(type(value) is type(x) for x in choices)
    elif annotation is bool:
        valid = type(value) is bool
    elif annotation is int:
        valid = type(value) is int
    elif annotation is float:
        valid = type(value) in (int, float) and math.isfinite(value)
    elif annotation is date:
        try:
            value = date.fromisoformat(value) if isinstance(value, str) else value
            valid = type(value) is date
        except ValueError:
            valid = False
    else:
        valid = isinstance(annotation, type) and issubclass(annotation, str) and isinstance(value, str)
    if not valid:
        raise ValueError(f"Invalid value for parameter {name}")
    for bound, comparison in (
        ("ge", lambda a, b: a >= b),
        ("gt", lambda a, b: a > b),
        ("le", lambda a, b: a <= b),
        ("lt", lambda a, b: a < b),
    ):
        if bound in metadata and not comparison(value, metadata[bound]):
            raise ValueError(f"Parameter {name} must satisfy {bound}={metadata[bound]}")
    return float(value) if annotation is float else value


@dataclass(frozen=True)
class Partition:
    """The partition an execution computes, which node code reads as `self.partition`.

    The key and the attribute values have the Python type a parameter of their type receives:
    `str` for text, `int` or `float` for a number, `bool`, and `datetime.date` for a date. A test
    sets one without Duckpad: `dp.Partition(key=date(2026, 1, 2), attributes={"region": "EU"})`.
    """

    key: str | int | float | bool | date
    # Read-only; the key alone identifies a partition, so it alone is hashed.
    attributes: Mapping[str, str | int | float | bool | date] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attributes", MappingProxyType(dict(self.attributes)))

    def __reduce__(self) -> tuple[type[Partition], tuple[object, dict[str, object]]]:
        # A mapping proxy cannot be pickled: copy.deepcopy and multiprocessing rebuild from a dict.
        return (type(self), (self.key, dict(self.attributes)))


class Outputs:
    """Fixed named tables, declared as annotated attributes."""

    def __init__(self, **values: object) -> None:
        names = get_type_hints(type(self))
        if set(values) != set(names):
            raise ValueError(f"Expected output names {sorted(names)}, received {sorted(values)}")
        self.__dict__.update(values)


class Node:
    """Fresh configuration per execution; override run and optionally write."""

    def __init_subclass__(
        cls, *, label: str | None = None, icon: Icon | None = None, color: Color | None = None
    ) -> None:
        """Name and style the node: `class Split(dp.Node, label="Split orders", icon="split")`.

        Duckpad reads these keywords and the class docstring from the code without running it.
        Neither is kept on the class, so run() never depends on how the node is presented, and
        renaming, restyling or describing a node keeps its results.
        """
        super().__init_subclass__()
        cls.__doc__ = None

    def __init__(self, **values: Any) -> None:
        annotations = get_type_hints(type(self))
        parameters = {k: v for k, v in annotations.items() if get_origin(v) is not ClassVar}
        unknown = values.keys() - parameters.keys()
        if unknown:
            raise ValueError(f"Unknown parameters: {', '.join(sorted(unknown))}")
        for name, annotation in parameters.items():
            declaration = getattr(type(self), name, _MISSING)
            metadata = declaration.metadata if isinstance(declaration, _Parameter) else {}
            default = declaration.default if isinstance(declaration, _Parameter) else declaration
            value = values.get(name, default)
            if value is _MISSING:
                raise ValueError(f"Missing parameter: {name}")
            setattr(self, name, validate_value(name, annotation, value, metadata))
        # Annotated here rather than on the class, where an annotation would declare a parameter.
        self.partition: Partition | None = None
        """The partition this execution computes, or None outside a partitioned run."""
        self._messages: list[dict[str, str]] = []
        self._checks: list[tuple[str, Relation, str]] = []
        self._artifacts: dict[str, str] = {}
        self._workspace: Path | None = None
        self._connections: dict[str, dict[str, Any]] = {}
        self._db: DuckDBPyConnection | None = None

    @property
    def db(self) -> DuckDBPyConnection:
        """The execution connection, also used by all tabular inputs and outputs."""
        if self._db is None:
            import duckdb

            self._db = duckdb.connect()
        return self._db

    def run(self, *args: Any, **kwargs: Any) -> Relation | Outputs | None:
        """Compute the outputs: declare one named `dp.Relation` argument per input.

        Return one `dp.Relation` for the `result` output, an instance of a nested `dp.Outputs`
        class for named outputs, or None for a node without outputs.
        """
        raise NotImplementedError("Declare run(self, ...) with one dp.Relation argument per input")

    def message(self, level: Literal["info", "warning", "error"], text: str) -> None:
        """Show a message in the node's results; an error fails the node."""
        if level not in ("info", "warning", "error"):
            raise ValueError("Message level must be info, warning or error")
        self._messages.append({"level": level, "message": str(text)})

    def check(
        self, name: str, failing_rows: Relation, *, severity: Literal["warning", "error"] = "error"
    ) -> None:
        """Declare a relation of failing rows, evaluated before write and publication."""
        if not isinstance(failing_rows, Relation) or severity not in ("warning", "error"):
            raise ValueError("A check requires a DuckDB relation and warning or error severity")
        self._checks.append((name, failing_rows, severity))

    def artifact(self, name: str) -> Path:
        """A staged downloadable file; it becomes visible only after successful execution."""
        if self._workspace is None:
            raise RuntimeError("Managed artifacts require a Duckpad execution")
        if not name or Path(name).name != name or name in (".", "..") or "/" in name or "\\" in name:
            raise ValueError("An artifact name must be a file name without a directory")
        path = Path(self._workspace) / name
        self._artifacts[name] = str(path)
        return path

    def connection(self, reference: str) -> dict[str, Any]:
        """Authorized connection settings, including secrets when Python is enabled."""
        if reference not in self._connections:
            raise PermissionError("Choose an authorized connection parameter before accessing its settings")
        return dict(self._connections[reference])

    def write(self) -> None:
        """Optional side effects after run and checks; arbitrary remote writes are not transactional."""
