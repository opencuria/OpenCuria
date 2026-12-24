"""Addresses of the workspace's own machine, as a preview shows them.

A page in the workspace reaches its servers on ``localhost``; in the user's
browser ``localhost`` is the user's machine. Each preview origin stands for
one local origin (``http://localhost:<port>``); the other app ports of the
workspace live under ``/__opencuria/port/<port>/`` of the same origin. The
ingress maps addresses the server writes into pages and headers; the bridge
maps those scripts build at runtime.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from apps.gateway.proxy import LOOPBACK_HOSTS

#: Path prefix of the workspace's other ports on a preview origin.
PORT_PREFIX = "/__opencuria/port/"
_PORT_PATH = re.compile(r"^/__opencuria/port/(\d{1,5})(/.*)?$")
#: ``scheme://loopback[:port]``, also JSON-escaped (``http:\/\/localhost``).
_LOCAL_URL = re.compile(
    rb"\b(https?|wss?):(?:\\?/){2}(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)"
    rb"(?::(\d{1,5}))?(?![\w.:-])",
    re.IGNORECASE,
)
#: Bytes kept back between chunks so an address split by a chunk is whole.
_TAIL = 64


def port_path(path: str) -> tuple[int, str] | None:
    """Return the port and the rest of a ``/__opencuria/port/<port>/…`` path."""
    match = _PORT_PATH.match(path)
    if match is None:
        return None
    port = int(match[1])
    if not 0 < port <= 65535 or match[1] != str(port):
        return None
    return port, match[2] or "/"


def port_base(port: int) -> str:
    """Return the path prefix of workspace port *port* on a preview origin."""
    return f"{PORT_PREFIX}{port}"


@dataclass(frozen=True)
class LocalAddresses:
    """Maps the workspace's loopback URLs onto one preview origin."""

    #: Scheme of the preview (http or https).
    scheme: str
    #: Host (with port) of the preview.
    host: str
    #: The workspace port this preview origin shows.
    port: int

    @property
    def local_origin(self) -> str:
        """The origin the preview stands for, e.g. ``http://localhost:5173``."""
        return f"http://localhost:{self.port}"

    def base(self, port: int) -> str:
        """Return the path prefix of workspace port *port* ("" for its own)."""
        return "" if port == self.port else port_base(port)

    def _loopback_base(self, host: str, port: int) -> str:
        """Return the path prefix of a loopback address on the preview origin.

        A preview on a port of a loopback host (``PUBLIC_URL`` on localhost) has
        such an address itself; that one is the preview, not a workspace port.
        """
        name = f"[{host}]" if ":" in host else host
        return "" if f"{name}:{port}" == self.host else self.base(port)

    def _origin(self, scheme: bytes) -> bytes:
        secure = self.scheme == "https"
        socket = scheme.lower().startswith(b"ws")
        name = (b"wss" if secure else b"ws") if socket else self.scheme.encode()
        return name + b"://" + self.host.encode()

    def _mapped(self, match: re.Match[bytes], *, paths: bool) -> bytes:
        scheme = match[1]
        default = 443 if scheme.lower() in (b"https", b"wss") else 80
        port = int(match[3]) if match[3] else default
        if not 0 < port <= 65535:
            return match[0]
        host = match[2].decode().lower().strip("[]")
        base = self._loopback_base(host, port).encode() if paths else b""
        return self._origin(scheme) + base

    def rewrite(self, data: bytes) -> bytes:
        """Point loopback URLs in *data* at the preview (with port paths)."""
        return _LOCAL_URL.sub(lambda match: self._mapped(match, paths=True), data)

    def rewrite_policy(self, policy: bytes) -> bytes:
        """Point loopback sources of a Content-Security-Policy at the preview."""
        return _LOCAL_URL.sub(lambda match: self._mapped(match, paths=False), policy)

    def locate(self, host: str, port: int) -> str | None:
        """Return the path prefix a redirect to a loopback address maps to.

        None for other hosts: those redirects leave the workspace.
        """
        return self._loopback_base(host, port) if host in LOOPBACK_HOSTS else None

    def page_filter(self) -> Callable[[AsyncIterator[bytes]], AsyncIterator[bytes]]:
        """Return a body filter that rewrites a streamed document."""

        async def rewrite(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
            held = b""
            async for chunk in chunks:
                held += chunk
                cut = max(0, len(held) - _TAIL)
                # Never cut through an address: keep it whole for the next round.
                for match in _LOCAL_URL.finditer(held, max(0, cut - _TAIL)):
                    if match.start() < cut < match.end():
                        cut = match.start()
                        break
                if cut:
                    yield self.rewrite(held[:cut])
                    held = held[cut:]
            if held:
                yield self.rewrite(held)

        return rewrite
