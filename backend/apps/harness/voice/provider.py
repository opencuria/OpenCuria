"""Speech-to-text HTTP transport using existing selected provider accounts."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

import httpx

from apps.harness.json_types import dict_items, is_object
from apps.harness.providers.base import ProviderError
from apps.harness.providers.egress import (
    MAX_CATALOG_BYTES,
    MAX_RESPONSE_BYTES,
    provider_client,
    read_limited,
)
from apps.harness.providers.openrouter import DEFAULT_BASE_URL
from common.exceptions import ConflictError

if TYPE_CHECKING:
    from apps.harness.providers.egress import AsyncHttpClient

_FORMATS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/aac": "aac",
    "audio/flac": "flac",
}
# Public catalog, keyed by base URL, contains no credentials or user data.
_catalog: dict[str, tuple[float, list[dict[str, str]]]] = {}


@dataclass(frozen=True)
class VoiceAccount:
    """Resolved server-side connection, never serialized to the client."""

    provider: str
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    #: Operator-allowed private hosts for this base URL (egress policy).
    private_hosts: frozenset[str] = frozenset()


class VoiceProviderError(Exception):
    """Safe public error that never contains provider bodies or credentials."""

    def __init__(self, message: str, *, status: int = 502) -> None:
        self.status = status
        super().__init__(message)


#: Models offered while the OpenRouter catalog is unavailable.
_FALLBACK_MODELS = [
    {"id": "openrouter/elevenlabs/scribe-v2", "name": "Scribe v2"},
    {"id": "openrouter/openai/whisper-large-v3", "name": "Whisper large v3"},
]

#: Public reasons and HTTP statuses for provider error statuses.
_REJECTED_FORMAT = (
    (
        "The speech model rejected this recording format or settings; "
        "try another speech model"
    ),
    409,
)
_STATUS_ERRORS: dict[int, tuple[str, int]] = {
    401: ("The speech provider rejected its credentials", 409),
    403: ("The speech provider rejected its credentials", 409),
    429: ("Speech provider rate limit reached; please retry", 429),
    400: _REJECTED_FORMAT,
    404: _REJECTED_FORMAT,
    415: _REJECTED_FORMAT,
    422: _REJECTED_FORMAT,
}


class _RequestOptions(TypedDict, total=False):
    """The parts of one provider request besides method and URL."""

    #: Request headers; absent: none.
    headers: dict[str, str]
    #: Query parameters; absent: none.
    params: dict[str, str]
    #: JSON body; absent: none.
    json: dict[str, object]
    #: Form fields; absent: none.
    data: dict[str, object]
    #: Multipart files (name, bytes, content type); absent: none.
    files: dict[str, tuple[str, bytes, str]]


@dataclass(frozen=True)
class _Recording:
    """Audio to transcribe, its upload format and MIME type."""

    audio: bytes
    fmt: str
    mime_type: str


def _catalog_entries(catalog: object) -> list[dict[str, str]]:
    """Return the speech models of an OpenRouter catalog body."""
    if not is_object(catalog):
        return []
    return [
        {
            "id": f"openrouter/{item['id']}",
            "name": str(item.get("name") or item["id"]),
        }
        for item in dict_items(catalog.get("data", []))
        if isinstance(item.get("id"), str)
    ][:250]


def _transcription_request(
    account: VoiceAccount, model: str, recording: _Recording, *, verbose: bool
) -> _RequestOptions:
    """Build one transcription request (verbose asks for timestamps)."""
    options: dict[str, object] = {
        "model": model,
        "temperature": 0,
        "response_format": "verbose_json" if verbose else "json",
    }
    request: _RequestOptions = {
        "headers": {"Authorization": f"Bearer {account.api_key}"}
    }
    if account.provider == "openrouter":
        if verbose:
            options["timestamp_granularities"] = ["segment", "word"]
        request["json"] = {
            **options,
            "input_audio": {
                "data": base64.b64encode(recording.audio).decode("ascii"),
                "format": recording.fmt,
            },
        }
        return request
    if verbose:
        options["timestamp_granularities[]"] = ["segment", "word"]
    request["data"] = options
    request["files"] = {
        "file": (f"dictation.{recording.fmt}", recording.audio, recording.mime_type)
    }
    return request


def _raise_for_status(status: int) -> None:
    """Raise the public error of a provider error status."""
    if status >= 400:
        message, public_status = _STATUS_ERRORS.get(
            status, ("Speech transcription failed", 502)
        )
        raise VoiceProviderError(message, status=public_status)


class VoiceProvider:
    """Bounded STT requests with portable structured-output fallback."""

    def __init__(self, client: AsyncHttpClient | None = None) -> None:
        self.client = client

    @asynccontextmanager
    async def _http(
        self, account: VoiceAccount, http_timeout: httpx.Timeout | float
    ) -> AsyncGenerator[AsyncHttpClient, None]:
        """Use the injected client (tests) or one bound by the egress policy."""
        if self.client is not None:
            yield self.client
            return
        async with provider_client(
            account.base_url,
            provider=account.provider,
            http_timeout=http_timeout,
            private_hosts=account.private_hosts,
        ) as client:
            yield client

    @staticmethod
    async def _json(
        client: AsyncHttpClient,
        method: str,
        url: str,
        limit: int,
        **request: Unpack[_RequestOptions],
    ) -> tuple[int, object]:
        """Send one request and decode a bounded JSON body (None if not JSON)."""
        async with client.stream(method, url, **request) as response:
            if response.is_error:
                return response.status_code, None
            raw = await read_limited(
                response, limit, provider="voice", label="Speech provider"
            )
        try:
            return response.status_code, json.loads(raw)
        except ValueError:
            return response.status_code, None

    async def models(self, account: VoiceAccount) -> list[dict[str, str]]:
        """Discover OpenRouter STT models; compatible services accept custom IDs."""
        if account.provider != "openrouter":
            return [{"id": "openai-compatible/whisper-1", "name": "Whisper"}]
        key = account.base_url.rstrip("/")
        cached = _catalog.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        # A custom ID remains possible while the catalog service is unavailable.
        models = await self._catalog_models(account, key) or list(_FALLBACK_MODELS)
        _catalog[key] = (time.monotonic() + 300, models)
        return models

    async def _catalog_models(
        self, account: VoiceAccount, key: str
    ) -> list[dict[str, str]]:
        """Return the catalog's speech models, or none when it is unavailable."""
        try:
            async with self._http(account, 10) as client:
                status, catalog = await self._json(
                    client,
                    "GET",
                    f"{key}/models",
                    MAX_CATALOG_BYTES,
                    params={"output_modalities": "transcription"},
                )
        except (httpx.HTTPError, ProviderError, ValueError):
            return []
        return [] if status >= 400 else _catalog_entries(catalog)

    async def transcribe(
        self, account: VoiceAccount, model: str, audio: bytes, mime_type: str
    ) -> dict[str, Any]:
        """Prefer provider timestamps and retry plain JSON only if unsupported."""
        try:
            return await asyncio.wait_for(
                self._transcribe(account, model, audio, mime_type), timeout=180
            )
        except TimeoutError as exc:
            raise VoiceProviderError(
                "Speech transcription timed out; please retry", status=504
            ) from exc

    async def _transcribe(
        self, account: VoiceAccount, model: str, audio: bytes, mime_type: str
    ) -> dict[str, Any]:
        mime = mime_type.split(";", 1)[0]
        fmt = _FORMATS.get(mime.strip().lower())
        if fmt is None:
            raise ValueError("Unsupported recording format")
        recording = _Recording(audio, fmt, mime)
        url = f"{account.base_url.rstrip('/')}/audio/transcriptions"
        try:
            async with self._http(account, httpx.Timeout(180, connect=10)) as client:
                for verbose in (True, False):
                    request = _transcription_request(
                        account, model, recording, verbose=verbose
                    )
                    status, result = await self._json(
                        client, "POST", url, MAX_RESPONSE_BYTES, **request
                    )
                    if status in (400, 422) and verbose:
                        continue
                    _raise_for_status(status)
                    if not is_object(result) or not isinstance(result.get("text"), str):
                        raise VoiceProviderError(
                            "Speech provider returned no transcript"
                        )
                    return result
        except httpx.TimeoutException as exc:
            raise VoiceProviderError(
                "Speech transcription timed out; please retry", status=504
            ) from exc
        except (httpx.HTTPError, ProviderError, ValueError) as exc:
            raise VoiceProviderError("Speech provider could not be reached") from exc
        raise ConflictError("Speech model does not support transcription")
