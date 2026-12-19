import duckdb
import pytest
from lineage_contract import install
from pydantic_ai import models

from duckpad import auth
from duckpad.services import Services

# Unit tests must never contact paid model APIs.
models.ALLOW_MODEL_REQUESTS = False
install()


@pytest.fixture(autouse=True)
def fast_password_hashes(monkeypatch):
    """Derive password hashes cheaply; `test_new_password_hashes_use_the_recommended_cost` checks the real cost."""
    monkeypatch.setattr(auth, "PASSWORD_COST", 4)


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
