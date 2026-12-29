"""The only way out to the project's releases: the pointer file of a channel.

``OPENCURIA_RELEASE_POINTERS`` is configuration of the host like ``DATABASE_URL``,
not an address members choose, so a mirror may be private. The request says nothing
about the installation, follows no redirect, ends within ``REQUEST_SECONDS`` and reads
at most ``MAX_POINTER_BYTES``. The pointer is not signed: it can only name a version,
and the installer checks the signature of what it installs.
"""

from __future__ import annotations

import asyncio
from typing import Literal

import httpx
from django.conf import settings

from common.json_values import parse_json_object
from common.versions import Version

#: Wall-clock budget of the whole request, name resolution included.
REQUEST_SECONDS = 3.0
MAX_POINTER_BYTES = 64 * 1024
_SCHEMA = 1
_HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "identity",
    "User-Agent": "OpenCuria",
}

Channel = Literal["main", "dev"]


class NoPointerError(Exception):
    """There was no usable answer; *code* names the reason for the log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def channel_of(version: Version) -> Channel:
    """Return the channel that a released version belongs to."""
    return "dev" if version.is_preview else "main"


async def newest_release(channel: Channel) -> Version:
    """Return the newest release of *channel*.

    Raises:
        NoPointerError: No answer in time, or none that names a release.
    """
    address = f"{settings.OPENCURIA_RELEASE_POINTERS}/{channel}.json"
    try:
        async with asyncio.timeout(REQUEST_SECONDS):
            body = await _read(address)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
        raise NoPointerError(type(exc).__name__) from exc
    return _released(body, channel)


async def _read(address: str) -> bytes:
    """Send the request straight through a transport (no client, no redirects)."""
    body = bytearray()
    async with httpx.AsyncHTTPTransport() as transport:
        response = await transport.handle_async_request(
            httpx.Request("GET", address, headers=_HEADERS)
        )
        try:
            if response.status_code != 200:
                raise NoPointerError(f"http_{response.status_code}")
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_POINTER_BYTES:
                    raise NoPointerError("too_long")
        finally:
            await response.aclose()
    return bytes(body)


def _released(body: bytes, channel: Channel) -> Version:
    try:
        pointer = parse_json_object(body) or {}
    except ValueError as exc:
        raise NoPointerError("not_json") from exc
    if pointer.get("schema") != _SCHEMA:
        raise NoPointerError("unknown_format")
    version = Version.parse(str(pointer.get("version")))
    if version.is_development or channel_of(version) != channel:
        raise NoPointerError("no_release_of_channel")
    return version
