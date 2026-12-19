"""`clean` keeps the values every JSON reader reads back exactly and converts every other one.

Other values convert as a JSON round trip does, and integers beyond ±(2^53 - 1) become their
digits; `jsonable` keeps integers of any size.
"""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from types import SimpleNamespace

import pytest

from duckpad import util
from duckpad.util import clean, jsonable


class Level(IntEnum):
    HIGH = 3


class Site(StrEnum):
    LYON = "lyon"


class Kind(Enum):
    RAW = "raw"


class Text(str):
    __slots__ = ()


class Ratio(float):
    pass


@pytest.mark.parametrize(
    "value", [None, True, False, 0, -7, 2**53 - 1, -(2**53 - 1), "", "Relevés", 0.0, -0.0, 1.5, 1e308]
)
def test_clean_returns_json_scalars_as_they_are(value):
    result = clean(value)
    # The representation tells -0.0 from 0.0 and True from 1.
    assert type(result) is type(value) and repr(result) == repr(value)


@pytest.mark.parametrize(
    "value",
    [
        2**53,
        -(2**53),
        9007199254740993,
        # hash('x'), a UBIGINT surrogate key.
        9649651756170474746,
        2**127 - 1,
        -(2**127),
        2**128 - 1,
    ],
)
def test_clean_writes_integers_beyond_exact_doubles_as_their_digits(value):
    assert clean(value) == str(value)
    assert clean([value, {"key": (value, 1)}]) == [str(value), {"key": [str(value), 1]}]
    assert jsonable([value, {"key": (value, 1)}]) == [value, {"key": [value, 1]}]


def test_jsonable_converts_every_other_value_as_clean():
    row = (2**70, Decimal("1.10"), float("nan"), date(2026, 1, 2), Level.HIGH, b"\x01", {2**64: None})
    assert jsonable(row) == [2**70, "1.10", "nan", "2026-01-02", 3, "01", {str(2**64): None}]
    assert clean(row) == [str(2**70), "1.10", "nan", "2026-01-02", 3, "01", {str(2**64): None}]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (float("nan"), "nan"),
        (float("inf"), "inf"),
        (float("-inf"), "-inf"),
        (Ratio("nan"), "nan"),
        (Decimal("12.340"), "12.340"),
        (Decimal("NaN"), "NaN"),
        (date(2026, 12, 7), "2026-12-07"),
        (datetime(2026, 12, 7, 9, 30, 0, 250, tzinfo=UTC), "2026-12-07T09:30:00.000250+00:00"),
        (time(9, 30), "09:30:00"),
        (timedelta(days=1, seconds=5), "1 day, 0:00:05"),
        (b"\x00\xff", "00ff"),
        (bytearray(b"ab"), "bytearray(b'ab')"),
        (uuid.UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        ({1}, "{1}"),
        (Kind.RAW, "Kind.RAW"),
        # Subclasses of JSON scalars become the plain value JSON reads back.
        (Level.HIGH, 3),
        (Site.LYON, "lyon"),
        (Text("x"), "x"),
        (Ratio(1.5), 1.5),
    ],
)
def test_clean_converts_values_json_cannot_represent(value, expected):
    result = clean(value)
    assert result == expected and type(result) is type(expected)


def test_clean_converts_nested_rows_and_writes_keys_as_text():
    row = (
        1,
        "Lyon",
        None,
        2.5,
        float("inf"),
        Decimal("1.10"),
        [date(2026, 1, 2), (True, b"\x01")],
        {1: {None: float("nan")}, date(2026, 1, 2): (1,), False: Level.HIGH},
    )
    result = clean([row])
    assert result == [
        [
            1,
            "Lyon",
            None,
            2.5,
            "inf",
            "1.10",
            ["2026-01-02", [True, "01"]],
            {"1": {"None": "nan"}, "2026-01-02": [1], "False": 3},
        ]
    ]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_clean_reads_a_wide_page_without_serializing_each_value(monkeypatch):
    page = [
        (index, "Lyon", None, True, 61.5, Decimal("6.50"), date(2026, 11, 3), 2**63 - 1) * 50
        for index in range(100)
    ]

    def serialized(*args, **kwargs):
        raise AssertionError("A result value needs no JSON round trip")

    monkeypatch.setattr(util, "json", SimpleNamespace(dumps=serialized, loads=serialized))
    assert clean(page)[99] == [99, "Lyon", None, True, 61.5, "6.50", "2026-11-03", str(2**63 - 1)] * 50
