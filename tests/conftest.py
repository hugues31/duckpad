import duckdb
import pytest
from pydantic_ai import models

from duckpad.services import Services

# Unit tests must never contact paid model APIs.
models.ALLOW_MODEL_REQUESTS = False


@pytest.fixture
def services(tmp_path):
    instance = Services.open(tmp_path / "instance", isolated=False, enforce_access=False)
    yield instance.store, instance.projects, instance.catalog, instance.engine
    instance.close()


@pytest.fixture(scope="session")
def excel_cache(tmp_path_factory):
    """An extension cache holding excel, as an instance administrator would install it."""
    cache = tmp_path_factory.mktemp("excel-extensions")
    with duckdb.connect(config={"extension_directory": str(cache)}) as db:
        db.execute("INSTALL excel")
        db.execute("LOAD excel")
    return cache


def pytest_terminal_summary(terminalreporter):
    """Report the extended matrix's share of the existing xdist workers' time."""
    seconds = {}
    for reports in terminalreporter.stats.values():
        for report in reports:
            if not isinstance(report, pytest.TestReport) or not report.nodeid.startswith(
                "tests/test_lineage_inventory.py::"
            ):
                continue
            worker = getattr(report, "worker_id", "local")
            seconds[worker] = seconds.get(worker, 0) + report.duration
    if seconds:
        terminalreporter.write_line(
            "Extended lineage inventory worker time: "
            + ", ".join(f"{worker} {duration:.1f}s" for worker, duration in sorted(seconds.items()))
            + f" (mean {sum(seconds.values()) / len(seconds):.1f}s)"
        )
