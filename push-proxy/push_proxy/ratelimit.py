"""In-memory limits per client: token buckets, in-flight caps, recent keys.

Every structure tracks a bounded number of keys.
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections import OrderedDict
from collections.abc import Sequence

from .config import IPNetwork


def client_address(
    peer: str, forwarded_for: Sequence[str], trusted: Sequence[IPNetwork]
) -> str:
    """Return the client's IP: the last X-Forwarded-For entry from a trusted proxy.

    The reverse proxy in front sets or appends the address it saw, so only the
    last entry is trustworthy; earlier entries come from the client.
    """
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not forwarded_for or not any(peer_ip in network for network in trusted):
        return peer
    last = forwarded_for[-1].rsplit(",", 1)[-1].strip()
    # Some proxies add the client's port: 203.0.113.9:4711, [2001:db8::1]:4711.
    if last.startswith("[") and "]" in last:
        last = last[1 : last.index("]")]
    elif last.count(":") == 1:
        last = last.partition(":")[0]
    try:
        return str(ipaddress.ip_address(last))
    except ValueError:
        return peer


def client_key(address: str) -> str:
    """Rate-limit key of a client address: IPv4 address or IPv6 /64 network.

    One IPv6 subscriber usually holds a whole /64, so per-address limits would
    not limit anything there.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


def network_key(address: str) -> str:
    """Rate-limit key of a client's network: IPv4 /24 or IPv6 /48.

    One party easily holds many addresses of such a network (a free tunnel
    broker /48 alone has 65,536 /64s), so the network gets a limit of its own.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    prefix = 24 if isinstance(ip, ipaddress.IPv4Address) else 48
    return str(ipaddress.ip_network((ip, prefix), strict=False))


class RateLimiter:
    """Allow `burst` requests at once, refilled at `rate` per second and key.

    Only keys that still lack tokens are tracked: a refilled bucket is like a new
    one. Least recently used keys are forgotten beyond `max_keys`, which can only
    make the limiter more lenient, never use unbounded memory. Limits are per
    process; run one proxy process or accept proportionally higher limits.
    """

    def __init__(self, rate: float, burst: int, max_keys: int = 100_000) -> None:
        self.rate = rate
        self.burst = burst
        self.max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def acquire(self, key: str, now: float | None = None) -> int:
        """Take a token; return 0, or the seconds until the next one is available."""
        current = time.monotonic() if now is None else now
        tokens, updated = self._buckets.pop(key, (float(self.burst), current))
        tokens = min(float(self.burst), tokens + (current - updated) * self.rate)
        retry_after = 0
        if tokens >= 1:
            tokens -= 1
        else:
            retry_after = max(1, math.ceil((1 - tokens) / self.rate))
        self._buckets[key] = (tokens, current)
        self._forget(refilled=current - self.burst / self.rate)
        return retry_after

    def _forget(self, refilled: float) -> None:
        """Drop buckets last used up to *refilled* and those beyond `max_keys`."""
        while self._buckets:
            oldest, (_, updated) = next(iter(self._buckets.items()))
            if updated > refilled and len(self._buckets) <= self.max_keys:
                return
            del self._buckets[oldest]


class ConcurrencyLimiter:
    """At most `limit` requests in flight per key.

    Tracks only keys with requests in flight, so memory is bounded by the
    server's own connection limit.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._active: dict[str, int] = {}

    def acquire(self, key: str) -> bool:
        """Take a slot; False when the key already has `limit` requests in flight."""
        count = self._active.get(key, 0)
        if count >= self.limit:
            return False
        self._active[key] = count + 1
        return True

    def release(self, key: str) -> None:
        """Free a slot taken with `acquire`."""
        count = self._active.get(key, 0) - 1
        if count > 0:
            self._active[key] = count
        else:
            self._active.pop(key, None)


class RecentKeys:
    """Keys remembered for `ttl` seconds; beyond `max_keys` the oldest are forgotten."""

    def __init__(self, ttl: float, max_keys: int = 100_000) -> None:
        self.ttl = ttl
        self.max_keys = max_keys
        self._added: OrderedDict[str, float] = OrderedDict()

    def add(self, key: str, now: float | None = None) -> None:
        """Remember *key* for the next `ttl` seconds."""
        self._added.pop(key, None)
        self._added[key] = time.monotonic() if now is None else now
        while len(self._added) > self.max_keys:
            self._added.popitem(last=False)

    def discard(self, key: str) -> None:
        """Forget *key*."""
        self._added.pop(key, None)

    def contains(self, key: str, now: float | None = None) -> bool:
        """Whether *key* was added less than `ttl` seconds ago."""
        added = self._added.get(key)
        if added is None:
            return False
        if (time.monotonic() if now is None else now) - added < self.ttl:
            return True
        del self._added[key]
        return False
