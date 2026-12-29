"""Which redirect URIs clients may use, and how requests match registrations.

Redirects go to HTTPS URLs, compared exactly, or to a loopback address of
the user's device (``localhost``, ``127.0.0.1``, ``[::1]``) over HTTP, where
native apps like Claude Code listen on a port they pick per sign-in: there
the port is ignored (RFC 8252 section 7.3).
"""

from __future__ import annotations

from urllib.parse import SplitResult, parse_qsl, urlencode, urlsplit, urlunsplit

#: Host names of the user's own device.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_URI_LENGTH = 2048


def _split(uri: str) -> SplitResult | None:
    """Return *uri* split, or None when it is no well-formed absolute URL."""
    if not uri or len(uri) > MAX_URI_LENGTH:
        return None
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in uri):
        return None
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname or "@" in parts.netloc or parts.fragment or port == 0:
        return None
    return parts


def is_loopback(uri: str) -> bool:
    """Whether *uri* is an HTTP URL of the user's own device."""
    parts = _split(uri)
    return (
        parts is not None
        and parts.scheme == "http"
        and parts.hostname in LOOPBACK_HOSTS
    )


def is_allowed(uri: str) -> bool:
    """Whether a client may register *uri* as a redirect URI."""
    parts = _split(uri)
    if parts is None:
        return False
    return parts.scheme == "https" or is_loopback(uri)


def matches(registered: str, requested: str) -> bool:
    """Whether *requested* is the registered redirect URI.

    Exact, except that a loopback URI may name any port.
    """
    if registered == requested:
        return True
    if not (is_loopback(registered) and is_loopback(requested)):
        return False
    known, asked = urlsplit(registered), urlsplit(requested)
    return (
        known.hostname == asked.hostname
        and (known.path or "/") == (asked.path or "/")
        and known.query == asked.query
    )


def host_of(uri: str) -> str:
    """Return the host a redirect goes to, as the consent page shows it."""
    parts = _split(uri)
    return "" if parts is None or parts.hostname is None else parts.hostname


def with_params(uri: str, params: dict[str, str]) -> str:
    """Return *uri* with *params* added to its query."""
    parts = urlsplit(uri)
    query = [*parse_qsl(parts.query, keep_blank_values=True), *params.items()]
    return urlunsplit(parts._replace(query=urlencode(query)))
