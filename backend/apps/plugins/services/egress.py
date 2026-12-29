"""Bounded HTTPS requests to public hosts: MCP Registry, icons and MCP probes.

Every hop is resolved once, checked to be public and pinned
(:mod:`common.public_egress`), so registry data cannot point the backend at
private networks. Redirects are followed by hand and checked the same way.
Synchronous: async callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from urllib.parse import urljoin, urlparse

import httpx
import structlog
from pydantic import JsonValue

from common.public_egress import EgressError, pinned_transport, resolve_public_addresses

log = structlog.get_logger(__name__)

TIMEOUT = httpx.Timeout(10.0, connect=5.0)
#: Wall-clock budget of one request including its redirects.
REQUEST_SECONDS = 15.0
MAX_REDIRECTS = 3
DEFAULT_MAX_BYTES = 512 * 1024
USER_AGENT = "OpenCuria (+https://opencuria.com)"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


class PublicFetchError(ValueError):
    """A public request failed; the message is safe to show."""


@dataclass(frozen=True)
class Outgoing:
    """One request: method, HTTPS URL, extra headers and an optional JSON body."""

    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict[str, str])
    json_body: JsonValue = None


@dataclass(frozen=True)
class EgressResponse:
    """A bounded response: status, lower-cased headers, body and final URL."""

    status: int
    url: str
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def content_type(self) -> str:
        """Return the media type without parameters, lower-cased."""
        return self.headers.get("content-type", "").split(";")[0].strip().lower()


def _checked(url: str) -> tuple[str, tuple[str, ...]]:
    """Return the host of an HTTPS *url* and its public addresses."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc:
        raise PublicFetchError("Only public HTTPS URLs can be fetched")
    try:
        port = parsed.port or 443
    except ValueError:
        raise PublicFetchError("The URL is invalid") from None
    try:
        return parsed.hostname, resolve_public_addresses(parsed.hostname, port)
    except EgressError:
        raise PublicFetchError("The host is not a public internet address") from None


def _send(outgoing: Outgoing, *, max_bytes: int, deadline: float) -> EgressResponse:
    """Send one hop straight through the pinned transport (no client, no redirects)."""
    host, addresses = _checked(outgoing.url)
    transport = pinned_transport(host, addresses, deadline=deadline)
    request = httpx.Request(
        outgoing.method,
        outgoing.url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
            **outgoing.headers,
        },
        json=outgoing.json_body,
        extensions={"timeout": TIMEOUT.as_dict()},
    )
    with transport:
        response = transport.handle_request(request)
        try:
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise PublicFetchError("The response is too large")
        finally:
            response.close()
    return EgressResponse(
        status=response.status_code,
        url=outgoing.url,
        body=bytes(body),
        headers={key.lower(): value for key, value in response.headers.items()},
    )


def request(
    outgoing: Outgoing,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    follow_redirects: bool = True,
    seconds: float = REQUEST_SECONDS,
) -> EgressResponse:
    """Send one bounded request to a public HTTPS URL.

    *seconds* is the wall-clock budget including redirects (downloads of
    archives need more than the default).

    Raises:
        PublicFetchError: For non-public or invalid targets, too many
            redirects, oversized bodies and every transport error (logged).
    """
    deadline = time.monotonic() + seconds
    for _ in range(MAX_REDIRECTS + 1):
        try:
            response = _send(outgoing, max_bytes=max_bytes, deadline=deadline)
        except PublicFetchError:
            raise
        except Exception:
            # Sanitizing boundary: callers see one message whatever failed.
            log.info(
                "plugin_egress_failed",
                host=urlparse(outgoing.url).hostname,
                exc_info=True,
                secret_safe=True,
            )
            raise PublicFetchError("The request failed") from None
        location = response.headers.get("location")
        if not follow_redirects or response.status not in _REDIRECTS or not location:
            return response
        outgoing = replace(outgoing, url=urljoin(outgoing.url, location))
        if response.status == 303:
            outgoing = replace(outgoing, method="GET", json_body=None)
    raise PublicFetchError("Too many redirects")


def get(
    url: str, *, max_bytes: int = DEFAULT_MAX_BYTES, seconds: float = REQUEST_SECONDS
) -> EgressResponse:
    """GET a public HTTPS URL, following checked redirects."""
    return request(Outgoing("GET", url), max_bytes=max_bytes, seconds=seconds)
