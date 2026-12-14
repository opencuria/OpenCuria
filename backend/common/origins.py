"""Origin checks for endpoints that authenticate with cookies.

Browsers attach cookies to requests other pages start: WebSockets ignore
CORS, and SameSite=Lax cookies reach every page of the same site, which web
previews on the server's own host or domain are. Endpoints with a cookie login
(the desktop viewer, web previews) therefore check the ``Origin`` header.
Browsers send it with every WebSocket handshake and every cross-origin
request, so a foreign or opaque (``null``) origin means another page started
the request. Requests without one are navigations or come from clients that
hold no browser cookies.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from urllib.parse import urlsplit

from django.conf import settings

#: ASGI request headers: lowercase names and raw values.
Headers = Iterable[tuple[bytes, bytes]]

_DEFAULT_PORTS = {"http": 80, "https": 443}
_SCHEMES = {"http": "http", "ws": "http", "https": "https", "wss": "https"}


def header_value(headers: Headers, name: bytes) -> str | None:
    """Return the first value of the header *name* (lowercase), else None."""
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1").strip()
    return None


def normalize_origin(value: str) -> str | None:
    """Return ``scheme://host[:port]`` without a default port, else None.

    Only http(s) origins without path, query, fragment or credentials count;
    ``null`` and anything else is no origin to trust.
    """
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    extras = parts.username is not None or parts.query or parts.fragment
    if scheme not in _DEFAULT_PORTS or not host or extras:
        return None
    if parts.path not in ("", "/"):
        return None
    if ":" in host:
        host = f"[{host}]"
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def host_origin(scope: Mapping[str, object], headers: Headers) -> str | None:
    """Return the origin a request was addressed to, from its ``Host``.

    The scheme is the one the proxy in front reports (``X-Forwarded-Proto``,
    the one trusted hop) or the connection's own.
    """
    host = header_value(headers, b"host")
    if not host:
        return None
    forwarded = (header_value(headers, b"x-forwarded-proto") or "").split(",")[0]
    raw_scheme = forwarded.strip().lower() or str(scope.get("scheme") or "http")
    return normalize_origin(f"{_SCHEMES.get(raw_scheme, 'http')}://{host}")


def web_app_origins() -> frozenset[str]:
    """Return the origins the web app is served from (``PUBLIC_URL``, CSRF)."""
    configured = [settings.PUBLIC_URL, *getattr(settings, "CSRF_TRUSTED_ORIGINS", [])]
    return frozenset(
        origin
        for origin in (normalize_origin(value) for value in configured if value)
        if origin is not None
    )


def origin_allowed(headers: Headers, allowed: Collection[str]) -> bool:
    """Whether the request's ``Origin`` is absent or one of *allowed*."""
    origin = header_value(headers, b"origin")
    if origin is None:
        return True
    return normalize_origin(origin) in allowed
