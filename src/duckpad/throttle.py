"""Attempt limits per client network and per account, kept in memory.

Clients are counted by network, because one IPv6 client usually holds a whole /64. Records are
ordered by their latest attempt, so expired ones are dropped from the front in constant time, and
their number is capped.
"""

import ipaddress
import math
import threading
import time
from collections import OrderedDict, deque

from .util import Problem

MAX_RECORDS = 100_000


def network(peer: str) -> str:
    """Whom limits count: an IPv4 address, or the /64 network of an IPv6 address."""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


class Throttle:
    """At most `limit` attempts per client network in any `window` of seconds."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self.lock = threading.Lock()
        self.recent: OrderedDict[str, deque[float]] = OrderedDict()

    def take(self, peer: str) -> tuple[str, float] | None:
        """Count an attempt; None when the client's network has no attempt left."""
        key, now = network(peer), time.time()
        with self.lock:
            while self.recent:
                oldest = next(iter(self.recent.values()))
                if oldest and oldest[-1] > now - self.window:
                    break
                self.recent.popitem(last=False)
            times = self.recent.pop(key, deque())
            while times and times[0] <= now - self.window:
                times.popleft()
            self.recent[key] = times
            if len(times) >= self.limit:
                return None
            times.append(now)
            if len(self.recent) > MAX_RECORDS:
                self.recent.popitem(last=False)
        return key, now

    def refund(self, attempt: tuple[str, float]) -> None:
        """Successful sign-ins do not count against the limit."""
        key, at = attempt
        with self.lock:
            times = self.recent.get(key)
            if times and at in times:
                times.remove(at)


class Backoff:
    """Slow down the guessing of one account's password, whatever networks it comes from.

    Every attempt counts as a failure until it succeeds, so parallel attempts cannot all pass.
    After `free` failures, each one doubles the wait before the next attempt, up to `longest`
    seconds. Unknown accounts are counted alike, so the delay reveals nothing about them.
    """

    def __init__(self, free: int = 5, longest: float = 60, memory: float = 3600) -> None:
        self.free, self.longest, self.memory = free, longest, memory
        self.lock = threading.Lock()
        self.failures: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def delay(self, failures: int) -> float:
        return 0 if failures < self.free else min(2 ** (failures - self.free), self.longest)

    def attempt(self, account: str) -> None:
        key, now = account.casefold(), time.time()
        with self.lock:
            while self.failures:
                _, last = next(iter(self.failures.values()))
                if last > now - self.memory:
                    break
                self.failures.popitem(last=False)
            failures, last = self.failures.pop(key, (0, 0.0))
            wait = self.delay(failures) - (now - last)
            if wait > 0:
                self.failures[key] = (failures, last)
                seconds = math.ceil(wait)
                raise Problem(
                    f"Too many failed attempts for this account. Try again in {seconds} "
                    f"second{'s' if seconds > 1 else ''}.",
                    429,
                )
            self.failures[key] = (failures + 1, now)
            if len(self.failures) > MAX_RECORDS:
                self.failures.popitem(last=False)

    def succeeded(self, account: str) -> None:
        with self.lock:
            self.failures.pop(account.casefold(), None)
