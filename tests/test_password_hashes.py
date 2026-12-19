"""Password hashes name their parameters; a sign-in upgrades an older hash without ending sessions."""

import pytest

from duckpad import auth
from duckpad.access import Access
from duckpad.auth import Auth, hash_password, outdated, password_parameters, verify_password
from duckpad.store import Store
from duckpad.util import Problem

PASSWORD = "hash-test-password"


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "instance")
    yield instance
    instance.close()


def test_new_password_hashes_use_the_recommended_cost(monkeypatch):
    # The suite derives hashes cheaply (see conftest.py); this is the production cost.
    monkeypatch.undo()
    encoded = hash_password(PASSWORD)
    assert encoded.startswith("$scrypt$ln=17,r=8,p=1$")
    cost, block_size, parallelism, salt, key = password_parameters(encoded)
    assert (cost, block_size, parallelism, len(salt), len(key)) == (17, 8, 1, 32, 64)
    assert verify_password(PASSWORD, encoded) and not verify_password(PASSWORD + "!", encoded)
    assert not outdated(encoded)


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "scrypt$ln=4,r=8,p=1$c2FsdA$a2V5",
        "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$a2V5",
        "$scrypt$ln=4,r=8,p=1$c2FsdA==$a2V5",
        "$scrypt$ln=04,r=8,p=1$c2FsdA$a2V5",
        "$scrypt$r=8,ln=4,p=1$c2FsdA$a2V5",
        "$scrypt$ln=4,r=8,p=1$c2FsdA",
        "$scrypt$ln=4,r=8,p=1$c2F-dA$a2V5",
        "$scrypt$ln=4,r=8,p=1$c2FsdA$a2V5$",
        "$scrypt$ln=4,r=8,p=1$c$a2V5",
    ],
)
def test_stored_hashes_are_read_strictly(encoded):
    with pytest.raises(ValueError, match=r"Unsupported password hash|Invalid base64"):
        password_parameters(encoded)


def test_a_sign_in_upgrades_an_older_hash_and_keeps_the_sessions(store, monkeypatch):
    accounts = Auth(store)
    user = accounts.create_user("worker", PASSWORD)
    first = accounts.login("worker", PASSWORD)
    older = store.get("user", user["id"])["password_hash"]
    assert older.startswith("$scrypt$ln=4,")
    monkeypatch.setattr(auth, "PASSWORD_COST", 5)
    # A wrong password derives a new hash too, so that it takes as long, but never stores it.
    with pytest.raises(Problem, match="Invalid username or password"):
        accounts.login("worker", PASSWORD + "!")
    assert store.get("user", user["id"])["password_hash"] == older
    second = accounts.login("worker", PASSWORD)
    upgraded = store.get("user", user["id"])
    assert upgraded["password_hash"].startswith("$scrypt$ln=5,r=8,p=1$")
    assert verify_password(PASSWORD, upgraded["password_hash"])
    assert upgraded["session_version"] == 0
    assert accounts.check(first)["id"] == accounts.check(second)["id"] == user["id"]
    # A current hash stays as it is.
    accounts.login("worker", PASSWORD)
    assert store.get("user", user["id"])["password_hash"] == upgraded["password_hash"]
    with pytest.raises(Problem, match="Invalid username or password"):
        accounts.login("worker", PASSWORD + "!")


def test_a_new_password_ends_every_session_of_the_account(store):
    accounts = Auth(store)
    user = accounts.create_user("worker", PASSWORD)
    other = accounts.create_user("other", PASSWORD)
    signed_in = accounts.login("worker", PASSWORD)
    unaffected = accounts.login("other", PASSWORD)
    Access(store).update_user(user["id"], {"password": PASSWORD + "-changed"})
    with pytest.raises(Problem, match="Authentication required"):
        accounts.check(signed_in)
    assert accounts.check(unaffected)["id"] == other["id"]
    renewed = accounts.login("worker", PASSWORD + "-changed")
    auth.reset_password(store, "worker")
    with pytest.raises(Problem, match="Authentication required"):
        accounts.check(renewed)
