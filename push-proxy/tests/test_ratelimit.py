"""Rate and concurrency limits, client addresses and keys."""

from __future__ import annotations

import ipaddress

import pytest

from push_proxy.ratelimit import (
    ConcurrencyLimiter,
    RateLimiter,
    RecentKeys,
    client_address,
    client_key,
    network_key,
)


def test_rate_limiter_refills_and_bounds_memory():
    limiter = RateLimiter(rate=1, burst=2, max_keys=2)
    assert limiter.acquire("a", now=0) == 0
    assert limiter.acquire("a", now=0) == 0
    assert limiter.acquire("a", now=0) == 1
    assert limiter.acquire("a", now=1.5) == 0
    limiter.acquire("b", now=2)
    limiter.acquire("c", now=2)
    assert "a" not in limiter._buckets
    assert len(limiter._buckets) == 2


ANY = (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))


LOCAL = (ipaddress.ip_network("127.0.0.1/32"),)


@pytest.mark.parametrize(
    ("peer", "forwarded", "trusted", "expected"),
    [
        # The reverse proxy appended the address it saw; the rest is spoofable.
        ("172.18.0.2", ["198.51.100.1, 203.0.113.9"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["198.51.100.1", "203.0.113.9"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["2001:db8::7"], ANY, "2001:db8::7"),
        ("172.18.0.2", [], ANY, "172.18.0.2"),
        ("172.18.0.2", ["not-an-ip"], ANY, "172.18.0.2"),
        ("172.18.0.2", ["203.0.113.9:4711"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["[2001:db8::7]:4711"], ANY, "2001:db8::7"),
        # Untrusted peers cannot choose their address.
        ("203.0.113.9", ["198.51.100.1"], LOCAL, "203.0.113.9"),
        ("127.0.0.1", ["198.51.100.1"], LOCAL, "198.51.100.1"),
    ],
)
def test_client_address_trusts_only_the_last_proxy_hop(
    peer, forwarded, trusted, expected
):
    assert client_address(peer, forwarded, trusted) == expected


def test_client_keys_group_ipv6_subscribers():
    assert client_key("203.0.113.9") == "203.0.113.9"
    assert client_key("2001:db8:1:2:aaaa::1") == client_key("2001:db8:1:2:bbbb::2")
    assert client_key("2001:db8:1:2::1") != client_key("2001:db8:1:3::1")
    assert client_key("::ffff:203.0.113.9") == "203.0.113.9"


def test_network_keys_group_ipv4_24_and_ipv6_48():
    assert network_key("203.0.113.9") == network_key("203.0.113.200")
    assert network_key("203.0.113.9") != network_key("203.0.114.9")
    assert network_key("2001:db8:1:2::1") == network_key("2001:db8:1:ffff::1")
    assert network_key("2001:db8:1::1") != network_key("2001:db8:2::1")
    assert network_key("::ffff:203.0.113.9") == "203.0.113.0/24"
    assert network_key("testclient") == "testclient"


def test_concurrency_limiter_caps_requests_in_flight_per_key():
    limiter = ConcurrencyLimiter(limit=2)
    assert limiter.acquire("a")
    assert limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    limiter.release("a")
    assert limiter.acquire("a")
    for key in ("a", "a", "b"):
        limiter.release(key)
    assert limiter._active == {}


def test_recent_keys_expire_and_stay_bounded():
    recent = RecentKeys(ttl=10, max_keys=2)
    recent.add("a", now=0)
    assert recent.contains("a", now=9)
    assert not recent.contains("a", now=10)
    assert "a" not in recent._added
    recent.add("b", now=0)
    recent.add("c", now=0)
    recent.add("d", now=0)
    assert list(recent._added) == ["c", "d"]
    recent.discard("c")
    assert not recent.contains("c", now=1)
