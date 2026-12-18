"""The Python SDK as node authors, their tests and their type checkers use it."""

import copy
import inspect
import pickle
import re
import subprocess
import sys
from dataclasses import FrozenInstanceError
from datetime import date
from pathlib import Path

import pytest

import duckpad as dp
from duckpad.python_contract import METADATA, parse_python

ROOT = Path(__file__).resolve().parents[1]
# The guides that show Python nodes; source archives ship them, but not docs/examples.
GUIDES = ("docs/PYTHON.md", "docs/PARTITIONS.md", "docs/ICONS.md", "README.md")


def test_documented_python_type_checks(tmp_path):
    """ty, like Pyright, accepts `minimum: int = dp.param(default=100)` and the rest of the SDK.

    ty infers nothing from an unannotated function: the next test keeps the SDK annotated, so a
    `dp.param` typed as anything but Any is caught here.
    """
    blocks = [
        block
        for guide in GUIDES
        for block in re.findall(r"```python\n(.*?)```", (ROOT / guide).read_text(encoding="utf-8"), re.DOTALL)
    ]
    assert blocks
    # A configuration of its own keeps any enclosing project's settings out.
    (tmp_path / "ty.toml").write_text("")
    for index, block in enumerate(blocks):
        (tmp_path / f"guide_{index}.py").write_text(block, encoding="utf-8")
    for example in (ROOT / "docs" / "examples" / "python").glob("*.py"):
        (tmp_path / example.name).write_bytes(example.read_bytes())
    result = subprocess.run(
        [sys.executable, "-m", "ty", "check", "--python", sys.prefix, "--error-on-warning", "."],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_sdk_declares_every_type():
    functions = [
        dp.param,
        dp.Outputs.__init__,
        dp.Node.__init__,
        dp.Node.__init_subclass__,
        dp.Node.db.fget,
        *(member for name, member in vars(dp.Node).items() if inspect.isfunction(member) and name[0] != "_"),
    ]
    for function in functions:
        signature = inspect.signature(function)
        assert signature.return_annotation is not signature.empty, function
        for parameter in signature.parameters.values():
            assert parameter.name in ("self", "cls") or parameter.annotation is not parameter.empty, function


def test_param_takes_the_keywords_duckpad_reads():
    assert set(inspect.signature(dp.param).parameters) == METADATA
    code = parse_python(
        "import duckpad as dp\n"
        "class Rank(dp.Node):\n"
        "    top: int = dp.param(default=3, label=None, ge=1)\n"
        "    def run(self) -> None: ...\n"
    )
    # None is the SDK default of every keyword but default: it means the keyword is left out.
    assert code["parameters"] == [
        {"name": "top", "type": "number", "python_type": "int", "default": 3, "ge": 1}
    ]


def test_a_partition_is_a_frozen_value_a_test_can_build():
    attributes = {"region": "EU"}
    partition = dp.Partition(key=date(2026, 1, 2), attributes=attributes)
    attributes["region"] = "US"
    assert partition == dp.Partition(key=date(2026, 1, 2), attributes={"region": "EU"})
    assert hash(partition) == hash(dp.Partition(key=date(2026, 1, 2)))
    assert dp.Partition(key="batch-1").attributes == {}
    with pytest.raises(TypeError):
        partition.attributes["region"] = "US"
    with pytest.raises(FrozenInstanceError):
        partition.key = date(2026, 1, 3)
    copied = pickle.loads(pickle.dumps(partition))
    assert copied == copy.deepcopy(partition) == partition
    assert copied.attributes == {"region": "EU"}

    class Export(dp.Node):
        def run(self) -> None:
            assert self.partition is not None
            self.message("info", f"{self.partition.key:%Y/%m/%d}/{self.partition.attributes['region']}.csv")

    node = Export()
    assert node.partition is None
    node.partition = partition
    node.run()
    assert node._messages == [{"level": "info", "message": "2026/01/02/EU.csv"}]
