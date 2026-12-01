"""In-memory token buckets with a bounded number of tracked keys."""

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
    """The client's IP: the last X-Forwarded-For entry when a trusted proxy sent it.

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


class RateLimiter:
    """Allow `burst` requests at once, refilled at `rate` per second and key.

    Least recently used keys are forgotten beyond `max_keys`, which can only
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
        while len(self._buckets) > self.max_keys:
            self._buckets.popitem(last=False)
        return retry_after
