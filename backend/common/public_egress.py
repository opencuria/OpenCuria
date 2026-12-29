"""Outbound connections restricted to public internet addresses.

Resolve a host once with :func:`resolve_public_addresses`, then pin every
connection to the checked addresses (:class:`PinnedBackend`,
:class:`AsyncPinnedBackend`, :func:`async_pinned_transport`). The HTTP client
never resolves the name again, so DNS rebinding cannot swap the target after
the check. Callers follow redirects themselves and check every hop. A sync
:class:`PinnedBackend` may also carry a wall-clock deadline that bounds every
socket operation, so a slow server cannot hold a request open. Compressed
bodies are decoded in small steps, so that callers' size limits hold.

Leaf module: no settings, ORM or application imports.
"""

from __future__ import annotations

import abc
import ipaddress
import socket
import ssl
import time
from collections.abc import Iterable
from dataclasses import dataclass

import httpcore
import httpx
from typing_extensions import override

from common.http_bodies import decode_in_steps

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

#: NAT64 well-known prefix (RFC 6052): translators reach the embedded IPv4.
_NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")


class EgressError(Exception):
    """An outbound destination is unresolvable or not public."""


class UnresolvableHostError(EgressError):
    """The host has no usable address."""


class NonPublicAddressError(EgressError):
    """The host resolves to at least one private, local or special address."""


def _embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the IPv4 destination a 6to4, Teredo or NAT64 address reaches."""
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    if address in _NAT64_PREFIX:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def is_public_address(address: IPAddress) -> bool:
    """Return True only for globally routable unicast addresses.

    IPv4-mapped IPv6 is judged as its IPv4 address; transition addresses must
    be public themselves and embed a public IPv4 address.
    """
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public_address(address.ipv4_mapped)
        embedded = _embedded_ipv4(address)
        if embedded is not None and not is_public_address(embedded):
            return False
    return address.is_global and not address.is_multicast


def resolve_public_addresses(host: str, port: int) -> tuple[str, ...]:
    """Resolve *host* once and return its addresses if every answer is public.

    Fails closed: resolver errors, invalid answers and a single non-public
    answer among public ones all raise :class:`EgressError`. IP literals go
    through the same resolver, so every notation is judged by its address.
    This call blocks; async callers run it in a worker thread.
    """
    try:
        results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        raise UnresolvableHostError(f"Host {host!r} could not be resolved") from None
    addresses: list[str] = []
    for result in results:
        try:
            address = ipaddress.ip_address(result[4][0])
        except ValueError:
            raise UnresolvableHostError(
                f"Host {host!r} returned an invalid address"
            ) from None
        if not is_public_address(address):
            raise NonPublicAddressError(
                f"Host {host!r} resolves to a private or local address"
            )
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        addresses.append(str(address))
    if not addresses:
        raise UnresolvableHostError(f"Host {host!r} could not be resolved")
    return tuple(dict.fromkeys(addresses))


def _pinned(host: str, addresses: Iterable[str]) -> tuple[str, tuple[str, ...]]:
    """Normalize a pin; an empty address list is a programming error."""
    checked = tuple(addresses)
    if not host or not checked:
        raise ValueError("A pinned connection needs a host and checked addresses")
    return host.lower(), checked


def _remaining(
    deadline: float | None, timeout: float | None, error: type[Exception]
) -> float | None:
    """Clamp a socket timeout to a deadline; raise *error* once it passed."""
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise error("Request deadline exceeded")
    return remaining if timeout is None else min(timeout, remaining)


class _DeadlineStream(httpcore.NetworkStream):
    """Bound every read, write and TLS handshake of a stream by one deadline.

    Per-read timeouts alone let a server drip one byte per timeout forever.
    """

    def __init__(self, inner: httpcore.NetworkStream, deadline: float) -> None:
        self._inner = inner
        self._deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        """Read until the deadline at the latest."""
        limit = _remaining(self._deadline, timeout, httpcore.ReadTimeout)
        return self._inner.read(max_bytes, limit)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """Write until the deadline at the latest."""
        limit = _remaining(self._deadline, timeout, httpcore.WriteTimeout)
        self._inner.write(buffer, limit)

    def close(self) -> None:
        """Close the wrapped stream."""
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        """Upgrade to TLS within the deadline and keep bounding the result."""
        limit = _remaining(self._deadline, timeout, httpcore.ConnectTimeout)
        upgraded = self._inner.start_tls(ssl_context, server_hostname, limit)
        return _DeadlineStream(upgraded, self._deadline)

    def get_extra_info(self, info: str) -> object:
        """Delegate connection metadata (e.g. the TLS object)."""
        return self._inner.get_extra_info(info)


class PinnedBackend(httpcore.NetworkBackend):
    """Sync httpcore backend that connects only to pre-checked addresses.

    With a monotonic *deadline*, connecting and every later socket operation
    end at that time, whatever the per-operation timeouts are.
    """

    def __init__(
        self,
        host: str,
        addresses: Iterable[str],
        *,
        deadline: float | None = None,
    ) -> None:
        self.host, self.addresses = _pinned(host, addresses)
        self.deadline = deadline
        self._inner = httpcore.SyncBackend()

    @override
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        """Connect to a checked address without resolving *host* again."""
        if host.lower() != self.host:
            raise httpcore.ConnectError("Connection escaped its pinned host")
        last_error: Exception | None = None
        for address in self.addresses:
            try:
                stream = self._inner.connect_tcp(
                    address,
                    port,
                    timeout=_remaining(self.deadline, timeout, httpcore.ConnectTimeout),
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue
            if self.deadline is None:
                return stream
            return _DeadlineStream(stream, self.deadline)
        raise httpcore.ConnectError("Pinned connection failed") from last_error

    @override
    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        """Reject local sockets."""
        raise httpcore.ConnectError("Local sockets are not allowed")

    @override
    def sleep(self, seconds: float) -> None:
        """Delegate retry back-off to the default backend."""
        self._inner.sleep(seconds)


@dataclass(frozen=True)
class TcpTarget:
    """One TCP connection httpcore asks a network backend to open."""

    host: str
    port: int
    timeout: float | None
    local_address: str | None
    socket_options: Iterable[httpcore.SOCKET_OPTION] | None


class TcpOnlyBackend(httpcore.AsyncNetworkBackend, abc.ABC):
    """Async httpcore backend that opens TCP connections only.

    Subclasses decide where a connection goes (:meth:`open_tcp`); local
    sockets are refused.
    """

    @override
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """Open the connection :meth:`open_tcp` decides on."""
        return await self.open_tcp(
            TcpTarget(host, port, timeout, local_address, socket_options)
        )

    @abc.abstractmethod
    async def open_tcp(self, target: TcpTarget) -> httpcore.AsyncNetworkStream:
        """Open a TCP connection to *target*."""

    @override
    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """Reject local sockets."""
        raise httpcore.ConnectError("Local sockets are not allowed")


class AsyncPinnedBackend(TcpOnlyBackend):
    """Async httpcore backend that connects only to pre-checked addresses."""

    def __init__(self, host: str, addresses: Iterable[str]) -> None:
        self.host, self.addresses = _pinned(host, addresses)
        self._inner = _anyio_backend()

    @override
    async def open_tcp(self, target: TcpTarget) -> httpcore.AsyncNetworkStream:
        """Connect to a checked address without resolving the host again."""
        if target.host.lower() != self.host:
            raise httpcore.ConnectError("Connection escaped its pinned host")
        last_error: Exception | None = None
        for address in self.addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    target.port,
                    timeout=target.timeout,
                    local_address=target.local_address,
                    socket_options=target.socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        raise httpcore.ConnectError("Pinned connection failed") from last_error

    @override
    async def sleep(self, seconds: float) -> None:
        """Delegate retry back-off to the default backend."""
        await self._inner.sleep(seconds)


# httpx has no public hook for a custom network backend: these transports
# replace their core pool, so the hostname is never resolved again after the
# address check. Proxies from the environment are ignored (trust_env=False).
class _PinnedHTTPTransport(httpx.HTTPTransport):
    def __init__(self, pool: httpcore.ConnectionPool) -> None:
        super().__init__(trust_env=False)
        self._pool = pool

    @override
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return decode_in_steps(super().handle_request(request))


class _AsyncPinnedHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self, pool: httpcore.AsyncConnectionPool) -> None:
        super().__init__(trust_env=False)
        self._pool = pool

    @override
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return decode_in_steps(await super().handle_async_request(request))


def _anyio_backend() -> httpcore.AsyncNetworkBackend:
    """Return httpcore's default async backend (anyio is a dependency of httpx)."""
    backend = httpcore.AnyIOBackend()
    if not isinstance(backend, httpcore.AsyncNetworkBackend):
        raise TypeError("httpcore.AnyIOBackend is not a network backend")
    return backend


def pinned_transport(
    host: str,
    addresses: Iterable[str],
    *,
    ssl_context: ssl.SSLContext | None = None,
    deadline: float | None = None,
) -> httpx.HTTPTransport:
    """Return a sync httpx transport pinned to checked addresses.

    Same guarantees as :func:`async_pinned_transport`; a monotonic *deadline*
    bounds the whole request (see :class:`PinnedBackend`).
    """
    return _PinnedHTTPTransport(
        httpcore.ConnectionPool(
            network_backend=PinnedBackend(host, addresses, deadline=deadline),
            ssl_context=ssl_context or httpx.create_ssl_context(),
            max_connections=1,
            max_keepalive_connections=0,
        )
    )


def async_pinned_transport(
    host: str,
    addresses: Iterable[str],
    *,
    ssl_context: ssl.SSLContext | None = None,
    max_connections: int = 1,
) -> httpx.AsyncHTTPTransport:
    """Return an httpx transport pinned to checked addresses.

    TLS still verifies the certificate and SNI against *host*. Proxies from
    the environment are ignored because a proxy would resolve the name itself.
    Connections are never reused; *max_connections* bounds concurrent requests
    (streaming protocols keep one response open while sending others).
    """
    return _AsyncPinnedHTTPTransport(
        httpcore.AsyncConnectionPool(
            network_backend=AsyncPinnedBackend(host, addresses),
            ssl_context=ssl_context or httpx.create_ssl_context(),
            max_connections=max_connections,
            max_keepalive_connections=0,
        )
    )
