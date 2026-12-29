"""Fetch Client ID Metadata Documents: bounded, public HTTPS only.

A client's ``client_id`` can be the HTTPS URL of a JSON document describing
it (draft-ietf-oauth-client-id-metadata-document). The URL comes from
whoever starts an authorization, so it is fetched through the OAuth
transport that never reaches the server's own network: public addresses
only, pinned against DNS rebinding, no redirects, bounded time and size.
How long a document may be reused follows its ``Cache-Control`` header,
within :data:`MAX_CACHE_SECONDS`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import JsonValue

from apps.credentials.exceptions import OAuthError
from apps.credentials.oauth import transport

#: Reuse a document at most this long, whatever its headers say.
MAX_CACHE_SECONDS = 24 * 60 * 60
#: Reuse a document without caching headers this long.
DEFAULT_CACHE_SECONDS = 60 * 60

_MAX_AGE = re.compile(r"(?:^|,)\s*(?:s-maxage|max-age)\s*=\s*\"?(\d+)", re.IGNORECASE)
_NO_CACHE = re.compile(r"(?:^|,)\s*(?:no-store|no-cache)\b", re.IGNORECASE)


class ClientMetadataError(Exception):
    """The metadata document cannot be fetched or is no JSON object."""


@dataclass(frozen=True)
class ClientDocument:
    """A fetched metadata document and how long it may be reused."""

    body: dict[str, JsonValue]
    cache_seconds: int


def is_document_url(client_id: str) -> bool:
    """Whether *client_id* has the form of a metadata document URL.

    HTTPS with a host and a path, no fragment, credentials or dot segments.
    """
    if not client_id or len(client_id) > 2048 or not client_id.isascii():
        return False
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in client_id):
        return False
    try:
        parts = urlsplit(client_id)
        port = parts.port
    except ValueError:
        return False
    segments = parts.path.split("/")
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and not parts.fragment
        and port != 0
        and parts.path not in ("", "/")
        and "." not in segments
        and ".." not in segments
    )


def cache_seconds(cache_control: str) -> int:
    """Return how long a document with *cache_control* may be reused."""
    if _NO_CACHE.search(cache_control):
        return 0
    found = _MAX_AGE.search(cache_control)
    if found is None:
        return DEFAULT_CACHE_SECONDS
    return min(int(found.group(1)), MAX_CACHE_SECONDS)


def fetch(url: str) -> ClientDocument:
    """Fetch the metadata document at *url* (a :func:`is_document_url`).

    Raises:
        ClientMetadataError: When it cannot be fetched or is no JSON object.
    """
    try:
        status, headers, body = transport.request("GET", url)
    except OAuthError as exc:
        raise ClientMetadataError(str(exc)) from exc
    if status != 200:
        raise ClientMetadataError(f"it answered HTTP {status}")
    if not isinstance(body, dict):
        raise ClientMetadataError("it is not a JSON object")
    control = next(
        (value for key, value in headers.items() if key.lower() == "cache-control"),
        "",
    )
    return ClientDocument(body=body, cache_seconds=cache_seconds(control))
