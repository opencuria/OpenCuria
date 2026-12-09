"""The pinned network backends: address order, arguments, refusals, back-off."""

from __future__ import annotations

import socket

import httpcore
import pytest

from common.public_egress import AsyncPinnedBackend, PinnedBackend

ADDRESSES = ("192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4")
SOCKET_OPTIONS = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
ESCAPED = r"^Connection escaped its pinned host$"
LOCAL = r"^Local sockets are not allowed$"
FAILED = r"^Pinned connection failed$"


class _Connects:
    """Stands in for httpcore's default backends; the listed addresses fail."""

    def __init__(self, failures: dict[str, Exception]) -> None:
        self.failures = failures
        self.calls: list[tuple[str, int, dict[str, object]]] = []
        self.stream = object()
        self.sleeps: list[float] = []

    def connect(self, host: str, port: int, **options: object) -> object:
        self.calls.append((host, port, options))
        failure = self.failures.get(host)
        if failure is not None:
            raise failure
        return self.stream


@pytest.fixture
def sync_connects(monkeypatch: pytest.MonkeyPatch) -> _Connects:
    connects = _Connects({
        "192.0.2.1": httpcore.ConnectError("refused"),
        "192.0.2.2": httpcore.ConnectTimeout("slow"),
    })  # fmt: skip
    monkeypatch.setattr(
        httpcore.SyncBackend,
        "connect_tcp",
        lambda _self, host, port, **options: connects.connect(host, port, **options),
    )
    monkeypatch.setattr(
        httpcore.SyncBackend,
        "sleep",
        lambda _self, seconds: connects.sleeps.append(seconds),
    )
    return connects


@pytest.fixture
def async_connects(monkeypatch: pytest.MonkeyPatch) -> _Connects:
    connects = _Connects({
        "192.0.2.1": httpcore.ConnectError("refused"),
        "192.0.2.2": httpcore.ConnectTimeout("slow"),
    })  # fmt: skip

    async def connect_tcp(_self, host: str, port: int, **options: object) -> object:
        return connects.connect(host, port, **options)

    async def sleep(_self, seconds: float) -> None:
        connects.sleeps.append(seconds)

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    monkeypatch.setattr(httpcore.AnyIOBackend, "sleep", sleep)
    return connects


def _expected_calls(*addresses: str) -> list[tuple[str, int, dict[str, object]]]:
    options: dict[str, object] = {
        "timeout": 2.5,
        "local_address": "192.0.2.99",
        "socket_options": SOCKET_OPTIONS,
    }
    return [(address, 443, options) for address in addresses]


def test_sync_backend_tries_the_checked_addresses_in_order(
    sync_connects: _Connects,
) -> None:
    backend = PinnedBackend("Pinned.Test", ADDRESSES)

    stream = backend.connect_tcp(
        "PINNED.test",
        443,
        timeout=2.5,
        local_address="192.0.2.99",
        socket_options=SOCKET_OPTIONS,
    )

    assert stream is sync_connects.stream
    assert sync_connects.calls == _expected_calls(*ADDRESSES[:3])


async def test_async_backend_tries_the_checked_addresses_in_order(
    async_connects: _Connects,
) -> None:
    backend = AsyncPinnedBackend("Pinned.Test", ADDRESSES)

    stream = await backend.connect_tcp(
        "PINNED.test",
        443,
        timeout=2.5,
        local_address="192.0.2.99",
        socket_options=SOCKET_OPTIONS,
    )

    assert stream is async_connects.stream
    assert async_connects.calls == _expected_calls(*ADDRESSES[:3])


def test_sync_backend_fails_with_the_last_address_s_error(
    sync_connects: _Connects,
) -> None:
    backend = PinnedBackend("pinned.test", ADDRESSES[:2])

    with pytest.raises(httpcore.ConnectError, match=FAILED) as raised:
        backend.connect_tcp("pinned.test", 443)

    assert raised.value.__cause__ is sync_connects.failures["192.0.2.2"]
    assert [call[0] for call in sync_connects.calls] == list(ADDRESSES[:2])


async def test_async_backend_fails_with_the_last_address_s_error(
    async_connects: _Connects,
) -> None:
    backend = AsyncPinnedBackend("pinned.test", ADDRESSES[:2])

    with pytest.raises(httpcore.ConnectError, match=FAILED) as raised:
        await backend.connect_tcp("pinned.test", 443)

    assert raised.value.__cause__ is async_connects.failures["192.0.2.2"]
    assert [call[0] for call in async_connects.calls] == list(ADDRESSES[:2])


def test_sync_backend_refuses_other_hosts_and_local_sockets(
    sync_connects: _Connects,
) -> None:
    backend = PinnedBackend("pinned.test", ADDRESSES)

    with pytest.raises(httpcore.ConnectError, match=ESCAPED):
        backend.connect_tcp("other.test", 443)
    with pytest.raises(httpcore.ConnectError, match=LOCAL):
        backend.connect_unix_socket("/run/docker.sock")
    assert sync_connects.calls == []


async def test_async_backend_refuses_other_hosts_and_local_sockets(
    async_connects: _Connects,
) -> None:
    backend = AsyncPinnedBackend("pinned.test", ADDRESSES)

    with pytest.raises(httpcore.ConnectError, match=ESCAPED):
        await backend.connect_tcp("other.test", 443)
    with pytest.raises(httpcore.ConnectError, match=LOCAL):
        await backend.connect_unix_socket("/run/docker.sock")
    assert async_connects.calls == []


async def test_backends_leave_retry_back_off_to_httpcore(
    sync_connects: _Connects, async_connects: _Connects
) -> None:
    PinnedBackend("pinned.test", ADDRESSES).sleep(0.25)
    await AsyncPinnedBackend("pinned.test", ADDRESSES).sleep(0.5)

    assert sync_connects.sleeps == [0.25]
    assert async_connects.sleeps == [0.5]
