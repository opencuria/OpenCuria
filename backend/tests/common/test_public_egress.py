"""Public-only outbound connections: address policy, resolution and pinning."""

from __future__ import annotations

import gzip
import ipaddress
import ssl
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpcore
import httpx
import pytest
from typing_extensions import override

from common import public_egress
from common.public_egress import (
    AsyncPinnedBackend,
    NonPublicAddressError,
    PinnedBackend,
    UnresolvableHostError,
    async_pinned_transport,
    is_public_address,
    pinned_transport,
    resolve_public_addresses,
)
from tests.support.tls import self_signed_certificate

#: Seconds for an answer: a busy machine may be late, and that is not what the
#: tests of the transports check.
_PATIENT = 60.0


@pytest.mark.parametrize(
    "address",
    ["8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"],
)
def test_global_unicast_addresses_are_public(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address)) is True


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.100.100.200",  # carrier-grade NAT, e.g. Alibaba Cloud metadata
        "0.0.0.0",  # noqa: S104 -- an address the check must refuse, not a bind
        "255.255.255.255",
        "224.0.0.1",
        "239.1.1.1",
        "198.18.0.1",
        "::1",
        "::",
        "fe80::1",
        "fd00::1",
        "ff02::1",
        "ff0e::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
        "2002:a00:1::",  # 6to4 of 10.0.0.1
        "2001:0:4136:e378:8000:63bf:f5ff:fffe",  # Teredo of 10.0.0.1
    ],
)
def test_private_local_and_special_addresses_are_not_public(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address)) is False


def test_resolution_returns_checked_unique_addresses(
    fake_dns: dict[str, list[str]],
) -> None:
    fake_dns["api.example"] = ["8.8.8.8", "::ffff:8.8.8.8", "2606:4700::1111"]
    assert resolve_public_addresses("api.example", 443) == (
        "8.8.8.8",
        "2606:4700::1111",
    )


@pytest.mark.parametrize("private", ["127.0.0.1", "10.0.0.7", "::1", "fd00::2"])
def test_one_private_answer_rejects_the_host(
    fake_dns: dict[str, list[str]], private: str
) -> None:
    """A rebinding name cannot hide a private answer behind a public one."""
    fake_dns["rebind.example"] = ["8.8.8.8", private]
    with pytest.raises(NonPublicAddressError):
        resolve_public_addresses("rebind.example", 443)


@pytest.mark.parametrize(
    "host", ["127.1", "2130706433", "0x7f000001", "::ffff:7f00:1", "localhost"]
)
def test_every_loopback_notation_is_rejected(
    fake_dns: dict[str, list[str]], host: str
) -> None:
    with pytest.raises(NonPublicAddressError):
        resolve_public_addresses(host, 80)


def test_resolver_failure_fails_closed(fake_dns: dict[str, list[str]]) -> None:
    fake_dns["missing.example"] = []
    with pytest.raises(
        UnresolvableHostError, match=r"^Host 'missing\.example' could not be resolved$"
    ):
        resolve_public_addresses("missing.example", 443)


def test_ip_literals_are_judged_by_the_system_resolver() -> None:
    """Literals never reach DNS, so the real resolver answers them offline."""
    assert resolve_public_addresses("8.8.8.8", 443) == ("8.8.8.8",)
    assert resolve_public_addresses("::ffff:8.8.8.8", 443) == ("8.8.8.8",)


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ([], r"^Host 'odd\.example' could not be resolved$"),
        (["not-an-address"], r"^Host 'odd\.example' returned an invalid address$"),
    ],
)
def test_unusable_resolver_answers_fail_closed(
    monkeypatch: pytest.MonkeyPatch, answers: list[str], message: str
) -> None:
    monkeypatch.setattr(
        public_egress.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", (answer, 443)) for answer in answers],
    )

    with pytest.raises(UnresolvableHostError, match=message):
        resolve_public_addresses("odd.example", 443)


@pytest.fixture
def host_echo_server() -> Iterator[int]:
    """Serve on 127.0.0.1 and answer with the request's Host header."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = (self.headers.get("Host") or "").encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        @override
        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture
def twice_compressed_server() -> Iterator[int]:
    """Serve on 127.0.0.1 a body that is compressed twice."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = gzip.compress(gzip.compress(b"text"))
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip, gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        @override
        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


async def test_transports_decode_bodies_in_steps(twice_compressed_server: int) -> None:
    """Else a few hundred bytes unpack to gigabytes before a reader counts them."""
    url = f"http://pinned.test:{twice_compressed_server}/"
    pin = ("pinned.test", ("127.0.0.1",))

    async with httpx.AsyncClient(transport=async_pinned_transport(*pin)) as client:
        with pytest.raises(httpx.DecodingError, match="compressed more than once"):
            await client.get(url)
    with (
        httpx.Client(transport=pinned_transport(*pin)) as client,
        pytest.raises(httpx.DecodingError, match="compressed more than once"),
    ):
        client.get(url)


async def test_async_transport_connects_to_the_checked_address_only(
    host_echo_server: int,
) -> None:
    """The name is never resolved again; other hosts cannot use the pin."""
    port = host_echo_server
    transport = async_pinned_transport("pinned.test", ("127.0.0.1",))
    async with httpx.AsyncClient(transport=transport, timeout=_PATIENT) as client:
        response = await client.get(f"http://pinned.test:{port}/")
        assert response.text == f"pinned.test:{port}"
        with pytest.raises(httpx.ConnectError, match="pinned host"):
            await client.get(f"http://other.test:{port}/")


async def test_async_transport_serves_concurrent_requests_when_allowed(
    host_echo_server: int,
) -> None:
    """An open streaming response must not block the next request."""
    port = host_echo_server
    url = f"http://pinned.test:{port}/"
    transport = async_pinned_transport("pinned.test", ("127.0.0.1",), max_connections=2)
    timeout = httpx.Timeout(_PATIENT, pool=1.0)
    async with (
        httpx.AsyncClient(transport=transport, timeout=timeout) as client,
        client.stream("GET", url),
    ):
        assert (await client.get(url)).text == f"pinned.test:{port}"


def test_sync_backend_rejects_other_hosts_and_local_sockets() -> None:
    backend = PinnedBackend("pinned.test", ("127.0.0.1",))
    with pytest.raises(httpcore.ConnectError, match="pinned host"):
        backend.connect_tcp("other.test", 80)
    with pytest.raises(httpcore.ConnectError, match="Local sockets"):
        backend.connect_unix_socket("/run/docker.sock")


@pytest.mark.parametrize(
    ("host", "addresses"), [("pinned.test", ()), ("", ("127.0.0.1",))]
)
def test_pin_requires_a_host_and_checked_addresses(
    host: str, addresses: tuple[str, ...]
) -> None:
    with pytest.raises(
        ValueError, match=r"^A pinned connection needs a host and checked addresses$"
    ):
        PinnedBackend(host, addresses)


class _RecordingStream(httpcore.NetworkStream):
    """A connected stream that records every operation reaching it."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.upgraded: _RecordingStream | None = None

    @override
    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.calls.append(("read", max_bytes, timeout))
        return b"data"

    @override
    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.calls.append(("write", buffer, timeout))

    @override
    def close(self) -> None:
        self.calls.append(("close",))

    @override
    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        self.calls.append(("start_tls", ssl_context, server_hostname, timeout))
        self.upgraded = _RecordingStream()
        return self.upgraded

    @override
    def get_extra_info(self, info: str) -> object:
        return f"info:{info}"


class _Clock:
    """A monotonic clock that moves only when a test moves it."""

    def __init__(self, now: float) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock(100.0)
    monkeypatch.setattr(public_egress, "time", clock)
    return clock


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float | None]]:
    """Record the address and timeout of every sync connect; return a stream."""
    attempts: list[tuple[str, float | None]] = []

    def connect_tcp(_self, host: str, _port: int, timeout=None, **_kwargs):
        attempts.append((host, timeout))
        return _RecordingStream()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
    return attempts


def test_a_deadline_reached_exactly_fails_the_connect(
    clock: _Clock, connects: list[tuple[str, float | None]]
) -> None:
    backend = PinnedBackend("pinned.test", ("127.0.0.1",), deadline=clock.now)

    with pytest.raises(httpcore.ConnectError, match="Pinned connection failed"):
        backend.connect_tcp("pinned.test", 443)
    assert connects == []


def test_operations_get_the_shorter_of_their_timeout_and_the_time_left(
    clock: _Clock, connects: list[tuple[str, float | None]]
) -> None:
    backend = PinnedBackend("pinned.test", ("127.0.0.1",), deadline=110.0)

    stream = backend.connect_tcp("pinned.test", 443, timeout=3.0)
    backend.connect_tcp("pinned.test", 443, timeout=30.0)
    backend.connect_tcp("pinned.test", 443)
    assert connects == [("127.0.0.1", 3.0), ("127.0.0.1", 10.0), ("127.0.0.1", 10.0)]

    context = ssl.create_default_context()
    assert stream.read(5, timeout=3.0) == b"data"
    stream.read(6)
    stream.write(b"x", timeout=2.0)
    stream.write(b"z", timeout=30.0)
    upgraded = stream.start_tls(context, "pinned.test", timeout=2.0)
    clock.now = 105.0
    upgraded.write(b"y", timeout=None)
    assert stream.get_extra_info("ssl_object") == "info:ssl_object"
    stream.close()

    inner = stream.__dict__["_inner"]
    assert isinstance(inner, _RecordingStream)
    assert inner.calls == [
        ("read", 5, 3.0),
        ("read", 6, 10.0),
        ("write", b"x", 2.0),
        ("write", b"z", 10.0),
        ("start_tls", context, "pinned.test", 2.0),
        ("close",),
    ]
    assert inner.upgraded is not None
    assert inner.upgraded.calls == [("write", b"y", 5.0)]
    clock.now = 110.0
    with pytest.raises(httpcore.ReadTimeout, match="deadline exceeded"):
        upgraded.read(1)


def test_a_passed_deadline_fails_the_connect_before_any_address(monkeypatch) -> None:
    connects: list[str] = []
    monkeypatch.setattr(
        httpcore.SyncBackend,
        "connect_tcp",
        lambda _self, host, *_args, **_kwargs: connects.append(host),
    )
    backend = PinnedBackend(
        "pinned.test", ("127.0.0.1", "::1"), deadline=time.monotonic() - 1
    )

    with pytest.raises(
        httpcore.ConnectError, match="Pinned connection failed"
    ) as error:
        backend.connect_tcp("pinned.test", 443)

    assert isinstance(error.value.__cause__, httpcore.ConnectTimeout)
    assert str(error.value.__cause__) == "Request deadline exceeded"
    assert connects == []


def test_after_the_deadline_no_stream_operation_reaches_the_socket(monkeypatch) -> None:
    inner = _RecordingStream()
    deadline = time.monotonic() + 0.01

    def connect_until_the_deadline(_self, *_args, **_kwargs) -> _RecordingStream:
        while time.monotonic() <= deadline:  # the connect uses up the whole budget
            pass
        return inner

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_until_the_deadline)
    stream = PinnedBackend(
        "pinned.test", ("127.0.0.1",), deadline=deadline
    ).connect_tcp("pinned.test", 443)

    with pytest.raises(httpcore.ReadTimeout, match="deadline exceeded"):
        stream.read(1)
    with pytest.raises(httpcore.WriteTimeout, match="deadline exceeded"):
        stream.write(b"x")
    with pytest.raises(httpcore.ConnectTimeout, match="deadline exceeded"):
        stream.start_tls(ssl.create_default_context(), "pinned.test")
    assert inner.calls == []


class _TLSServer:
    """An HTTPS echo server for ``pinned.test`` that counts its connections."""

    def __init__(self, directory) -> None:
        self.cert_file, key_file = self_signed_certificate(directory, "pinned.test")
        self.connections: set[tuple[str, int]] = set()
        connections = self.connections

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                connections.add(self.client_address)
                body = (self.headers.get("Host") or "").encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            @override
            def log_message(self, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(self.cert_file), str(key_file))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://pinned.test:{self.server.server_address[1]}/"

    def client_context(self) -> ssl.SSLContext:
        """A client context that trusts only this server's certificate."""
        return ssl.create_default_context(cafile=str(self.cert_file))


@pytest.fixture
def tls_server(tmp_path) -> Iterator[_TLSServer]:
    server = _TLSServer(tmp_path)
    thread = threading.Thread(target=server.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.server.shutdown()
        thread.join(timeout=2)
        server.server.server_close()


def test_sync_transport_verifies_tls_with_the_given_context_and_never_reuses(
    tls_server: _TLSServer,
) -> None:
    transport = pinned_transport(
        "pinned.test", ("127.0.0.1",), ssl_context=tls_server.client_context()
    )
    with httpx.Client(transport=transport, timeout=_PATIENT) as client:
        assert client.get(tls_server.url).text.startswith("pinned.test:")
        assert client.get(tls_server.url).status_code == 200

    assert len(tls_server.connections) == 2
    with (
        httpx.Client(
            transport=pinned_transport("pinned.test", ("127.0.0.1",)),
            timeout=_PATIENT,
        ) as client,
        pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
    ):
        client.get(tls_server.url)


async def test_async_transport_verifies_tls_with_the_given_context_and_never_reuses(
    tls_server: _TLSServer,
) -> None:
    transport = async_pinned_transport(
        "pinned.test", ("127.0.0.1",), ssl_context=tls_server.client_context()
    )
    async with httpx.AsyncClient(transport=transport, timeout=_PATIENT) as client:
        assert (await client.get(tls_server.url)).text.startswith("pinned.test:")
        assert (await client.get(tls_server.url)).status_code == 200

    assert len(tls_server.connections) == 2
    default = async_pinned_transport("pinned.test", ("127.0.0.1",))
    async with httpx.AsyncClient(transport=default, timeout=_PATIENT) as client:
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await client.get(tls_server.url)


def test_sync_transport_requests_end_at_its_deadline(host_echo_server: int) -> None:
    url = f"http://pinned.test:{host_echo_server}/"
    expired = pinned_transport(
        "pinned.test", ("127.0.0.1",), deadline=time.monotonic() - 1
    )
    open_ended = pinned_transport(
        "pinned.test", ("127.0.0.1",), deadline=time.monotonic() + 60
    )

    with httpx.Client(transport=open_ended, timeout=_PATIENT) as client:
        assert client.get(url).text == f"pinned.test:{host_echo_server}"
    with (
        httpx.Client(transport=expired) as client,
        pytest.raises(httpx.ConnectError, match="Pinned connection failed"),
    ):
        client.get(url)


def test_sync_transport_opens_one_connection_at_a_time(host_echo_server: int) -> None:
    url = f"http://pinned.test:{host_echo_server}/"
    transport = pinned_transport("pinned.test", ("127.0.0.1",))
    timeout = httpx.Timeout(_PATIENT, pool=0.2)
    with (
        httpx.Client(transport=transport, timeout=timeout) as client,
        client.stream("GET", url),
        pytest.raises(httpx.PoolTimeout),
    ):
        client.get(url)


async def test_async_transport_opens_one_connection_at_a_time_by_default(
    host_echo_server: int,
) -> None:
    url = f"http://pinned.test:{host_echo_server}/"
    transport = async_pinned_transport("pinned.test", ("127.0.0.1",))
    timeout = httpx.Timeout(_PATIENT, pool=0.2)
    async with (
        httpx.AsyncClient(transport=transport, timeout=timeout) as client,
        client.stream("GET", url),
    ):
        with pytest.raises(httpx.PoolTimeout):
            await client.get(url)


def test_transports_with_a_context_ignore_the_ssl_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Only the caller's context decides which certificates are trusted."""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    context = ssl.create_default_context()

    pinned_transport("pinned.test", ("127.0.0.1",), ssl_context=context)
    async_pinned_transport("pinned.test", ("127.0.0.1",), ssl_context=context)


def test_an_anyio_backend_that_is_no_network_backend_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(httpcore, "AnyIOBackend", object)

    with pytest.raises(
        TypeError, match=r"^httpcore\.AnyIOBackend is not a network backend$"
    ):
        AsyncPinnedBackend("pinned.test", ("127.0.0.1",))
