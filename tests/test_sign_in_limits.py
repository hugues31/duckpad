"""Password guessing limits: per client network, per account, and on current-password checks."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from duckpad import throttle
from duckpad.app import create_app
from duckpad.auth import LOGIN_ATTEMPTS

PASSWORD = "limits-test-password"


@pytest.fixture
def instance(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(throttle, "time", SimpleNamespace(time=lambda: clock.now))
    app = create_app(tmp_path / "instance", watch=False)
    with TestClient(app):
        app.state.auth.create_user("member", PASSWORD)
        yield app, clock


def client(app, address):
    return TestClient(app, client=(address, 50000))


def login(browser, password, username="member"):
    return browser.post("/api/login", json={"username": username, "password": password}).status_code


def test_ipv6_addresses_of_one_network_share_its_limit(instance):
    app, clock = instance
    for number in range(LOGIN_ATTEMPTS):
        # Different accounts, so that only the network limit applies.
        browser = client(app, f"2001:db8::{number + 1:x}")
        assert login(browser, "wrong password", f"user{number}") == 401
        clock.now += 1
    assert login(client(app, "2001:db8::ffff:1"), PASSWORD) == 429
    assert login(client(app, "2001:db8:0:1::1"), PASSWORD) == 200
    clock.now += 60
    assert login(client(app, "2001:db8::ffff:1"), PASSWORD) == 200


def test_failures_slow_down_an_account_from_every_network(instance):
    app, clock = instance
    for number in range(5):
        assert login(client(app, f"192.0.2.{number + 1}"), "wrong password") == 401
    # The next attempt waits a second, then each further failure doubles the wait.
    refused = client(app, "198.51.100.1").post(
        "/api/login", json={"username": "MEMBER", "password": PASSWORD}
    )
    assert refused.status_code == 429 and "Try again in 1 second." in refused.json()["error"]
    clock.now += 1
    assert login(client(app, "198.51.100.2"), "wrong password") == 401
    clock.now += 1
    assert login(client(app, "198.51.100.3"), PASSWORD) == 429
    clock.now += 1
    assert login(client(app, "198.51.100.3"), PASSWORD) == 200
    # Success resets the account, and unknown accounts slow down alike.
    assert login(client(app, "198.51.100.4"), "wrong password") == 401
    for number in range(5):
        assert login(client(app, f"203.0.113.{number + 1}"), "wrong password", "nobody") == 401
    assert login(client(app, "203.0.113.9"), "wrong password", "nobody") == 429


def test_parallel_attempts_count_before_their_result():
    accounts = throttle.Backoff()
    for _ in range(5):
        accounts.attempt("member")
    with pytest.raises(throttle.Problem, match="Too many failed attempts"):
        accounts.attempt("Member")


def test_the_current_password_check_shares_the_limits(instance):
    app, clock = instance
    browser = client(app, "192.0.2.1")
    assert login(browser, PASSWORD) == 200

    def change(current):
        return browser.post("/api/password", json={"current": current, "password": "new-password-123"})

    statuses = [change("wrong password").status_code for _ in range(6)]
    assert statuses == [403] * 5 + [429]
    assert change(PASSWORD).status_code == 429
    # From another network, the account still waits.
    assert login(client(app, "198.51.100.1"), PASSWORD) == 429
    clock.now += 2
    assert change(PASSWORD).status_code == 200
    assert login(client(app, "198.51.100.1"), "new-password-123") == 200


def test_a_browser_where_the_account_signed_in_is_never_locked_out(instance):
    app, clock = instance
    app.state.auth.create_user("other", PASSWORD)
    owner, elsewhere = client(app, "192.0.2.1"), client(app, "192.0.2.2")
    assert login(owner, PASSWORD) == 200
    assert login(elsewhere, PASSWORD, "other") == 200
    owner.post("/api/logout")
    # One failure each time the wait ends keeps the account waiting for everyone else.
    for number in range(10):
        login(client(app, f"198.51.100.{number + 1}"), "wrong password")
        clock.now += 1
    assert login(client(app, "203.0.113.1"), PASSWORD) == 429
    # Another account's browser, or a forged cookie, does not skip the wait.
    assert login(elsewhere, PASSWORD) == 429
    forged = client(app, "203.0.113.2")
    forged.cookies.set("duckpad_device", "dpenc:1:000000000000:AAAA", path="/api")
    assert login(forged, PASSWORD) == 429
    assert login(owner, PASSWORD) == 200
    # The network limit still applies to that browser.
    statuses = [login(owner, "wrong password") for _ in range(LOGIN_ATTEMPTS + 1)]
    assert statuses[-1] == 429 and set(statuses[:-1]) == {401}
