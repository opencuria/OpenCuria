"""Speech-to-text HTTP transport using existing selected provider accounts."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx

from apps.harness.providers.base import ProviderError
from apps.harness.providers.egress import (
    MAX_CATALOG_BYTES,
    MAX_RESPONSE_BYTES,
    provider_client,
    read_limited,
)
from apps.harness.providers.openrouter import DEFAULT_BASE_URL
from common.exceptions import ConflictError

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


class VoiceProvider:
    """Bounded STT requests with portable structured-output fallback."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client

    @asynccontextmanager
    async def _http(
        self, account: VoiceAccount, timeout: httpx.Timeout | float
    ) -> AsyncIterator[httpx.AsyncClient]:
        """Use the injected client (tests) or one bound by the egress policy."""
        if self.client is not None:
            yield self.client
            return
        async with provider_client(
            account.base_url,
            provider=account.provider,
            http_timeout=timeout,
            private_hosts=account.private_hosts,
        ) as client:
            yield client

    @staticmethod
    async def _json(
        client: httpx.AsyncClient, method: str, url: str, limit: int, **kwargs: Any
    ) -> tuple[int, Any]:
        """Send one request and decode a bounded JSON body (None if not JSON)."""
        async with client.stream(method, url, **kwargs) as response:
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
        try:
            async with self._http(account, 10) as client:
                status, catalog = await self._json(
                    client,
                    "GET",
                    f"{key}/models",
                    MAX_CATALOG_BYTES,
                    params={"output_modalities": "transcription"},
                )
                if status >= 400 or not isinstance(catalog, dict):
                    raise ValueError("Invalid catalog")
                data = catalog.get("data", [])
                if not isinstance(data, list):
                    raise ValueError("Invalid catalog models")
                models = [
                    {
                        "id": f"openrouter/{item['id']}",
                        "name": str(item.get("name") or item["id"]),
                    }
                    for item in data
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                ][:250]
                if not models:
                    raise ValueError("Empty catalog")
        except (httpx.HTTPError, ProviderError, ValueError, TypeError):
            # A custom ID remains possible while catalog service is unavailable.
            models = [
                {
                    "id": "openrouter/elevenlabs/scribe-v2",
                    "name": "Scribe v2",
                },
                {
                    "id": "openrouter/openai/whisper-large-v3",
                    "name": "Whisper large v3",
                },
            ]
        _catalog[key] = (time.monotonic() + 300, models)
        return models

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
        fmt = _FORMATS.get(mime_type.split(";", 1)[0].strip().lower())
        if fmt is None:
            raise ValueError("Unsupported recording format")
        try:
            async with self._http(account, httpx.Timeout(180, connect=10)) as client:
                for verbose in (True, False):
                    kwargs: dict[str, Any] = {
                        "headers": {"Authorization": f"Bearer {account.api_key}"}
                    }
                    options: dict[str, Any] = {
                        "model": model,
                        "temperature": 0,
                        "response_format": "verbose_json" if verbose else "json",
                    }
                    if verbose:
                        options["timestamp_granularities"] = ["segment", "word"]
                    if account.provider == "openrouter":
                        kwargs["json"] = {
                            **options,
                            "input_audio": {
                                "data": base64.b64encode(audio).decode("ascii"),
                                "format": fmt,
                            },
                        }
                    else:
                        if verbose:
                            options.pop("timestamp_granularities")
                            options["timestamp_granularities[]"] = ["segment", "word"]
                        kwargs["data"] = options
                        kwargs["files"] = {
                            "file": (
                                f"dictation.{fmt}",
                                audio,
                                mime_type.split(";", 1)[0],
                            )
                        }
                    status, result = await self._json(
                        client,
                        "POST",
                        f"{account.base_url.rstrip('/')}/audio/transcriptions",
                        MAX_RESPONSE_BYTES,
                        **kwargs,
                    )
                    if status in (400, 422) and verbose:
                        continue
                    if status in (401, 403):
                        raise VoiceProviderError(
                            "The speech provider rejected its credentials", status=409
                        )
                    if status == 429:
                        raise VoiceProviderError(
                            "Speech provider rate limit reached; please retry",
                            status=429,
                        )
                    if status in (400, 404, 415, 422):
                        raise VoiceProviderError(
                            "The speech model rejected this recording format or "
                            "settings; try another speech model",
                            status=409,
                        )
                    if status >= 400:
                        raise VoiceProviderError("Speech transcription failed")
                    if not isinstance(result, dict) or not isinstance(
                        result.get("text"), str
                    ):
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
