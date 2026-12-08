"""The suite refuses connections to the Redis of REDIS_URL and fails such tests."""

from __future__ import annotations

import socket

import pytest

from tests.support.redis_guard import GUARD, REDIS_PORT, RealRedisGuard


def test_a_connection_to_the_real_redis_is_refused_and_recorded():
    with (
        socket.socket() as sock,
        pytest.raises(ConnectionRefusedError, match="never connect to the real Redis"),
    ):
        sock.connect(("127.0.0.1", REDIS_PORT))

    assert GUARD.take() == [("127.0.0.1", REDIS_PORT)]


def test_other_ports_stay_reachable():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass

    assert GUARD.take() == []


def test_the_guard_ignores_other_events_and_addresses():
    guard = RealRedisGuard(6379)

    guard("open", ("settings.json", "r", 0))
    guard("socket.connect", (object(), "/run/redis.sock"))
    guard("socket.connect", (object(), ("::1", 6380, 0, 0)))
    with pytest.raises(ConnectionRefusedError):
        guard("socket.connect", (object(), ("::1", 6379, 0, 0)))

    assert guard.take() == [("::1", 6379, 0, 0)]
    assert guard.take() == []
