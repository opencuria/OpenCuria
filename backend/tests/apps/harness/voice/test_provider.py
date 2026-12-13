"""Tests for the speech-to-text transport over selected provider accounts."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from apps.harness.voice import provider as voice_provider
from apps.harness.voice.provider import VoiceAccount, VoiceProvider, VoiceProviderError

Handler = Callable[[httpx.Request], httpx.Response]
OPENROUTER = VoiceAccount("openrouter", "secret")
COMPATIBLE = VoiceAccount("openai-compatible", "key", "https://speech.example/v1/")


@pytest.fixture(autouse=True)
def empty_catalog() -> Iterator[None]:
    voice_provider._catalog.clear()
    yield
    voice_provider._catalog.clear()


async def _transcribe(
    handler: Handler,
    account: VoiceAccount = OPENROUTER,
    mime_type: str = "audio/wav",
) -> dict[str, Any]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await VoiceProvider(client).transcribe(
            account, "test", b"audio", mime_type
        )


async def _models(
    handler: Handler, account: VoiceAccount = OPENROUTER
) -> list[dict[str, str]]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await VoiceProvider(client).models(account)


async def test_provider_verbose_fallback() -> None:
    """Unsupported verbose output retries once without timestamp options."""
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        assert body["temperature"] == 0
        if body["response_format"] == "verbose_json":
            return httpx.Response(400, json={"error": "unsupported format"})
        return httpx.Response(200, json={"text": "hello"})

    result = await _transcribe(respond, mime_type="audio/webm;codecs=opus")
    assert result == {"text": "hello"}
    assert len(requests) == 2
    assert "timestamp_granularities" not in requests[-1]
    assert requests[-1]["input_audio"]["format"] == "webm"


@pytest.mark.parametrize(("status", "expected"), [(401, 409), (429, 429), (500, 502)])
async def test_provider_errors_redact_body(status: int, expected: int) -> None:
    """Upstream bodies may contain secrets and must never escape through REST."""
    with pytest.raises(VoiceProviderError) as exc:
        await _transcribe(lambda request: httpx.Response(status, text="SECRET API KEY"))
    assert exc.value.status == expected
    assert "SECRET" not in str(exc.value)


async def test_provider_timeout() -> None:
    """Timeout errors keep raw request data private."""

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("secret")

    with pytest.raises(VoiceProviderError) as exc:
        await _transcribe(timeout)
    assert exc.value.status == 504
    assert "secret" not in str(exc.value)


async def test_openrouter_request_asks_for_word_and_segment_timestamps() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "hi", "words": []})

    assert await _transcribe(respond) == {"text": "hi", "words": []}
    (request,) = seen
    assert str(request.url) == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer secret"
    body = json.loads(request.content)
    assert body["model"] == "test"
    assert body["response_format"] == "verbose_json"
    assert body["timestamp_granularities"] == ["segment", "word"]
    assert body["input_audio"] == {"data": "YXVkaW8=", "format": "wav"}


async def test_compatible_service_gets_a_multipart_upload() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "hi"})

    assert await _transcribe(respond, COMPATIBLE, "Audio/MPEG;x=1") == {"text": "hi"}
    (request,) = seen
    assert str(request.url) == "https://speech.example/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'filename="dictation.mp3"' in body
    assert b"Content-Type: Audio/MPEG\r\n" in body
    assert b'name="timestamp_granularities[]"' in body
    assert b'name="response_format"\r\n\r\nverbose_json' in body


@pytest.mark.parametrize("status", [400, 422])
async def test_plain_retry_happens_once_and_its_refusal_is_public(status: int) -> None:
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["response_format"])
        return httpx.Response(status, text="detail")

    with pytest.raises(VoiceProviderError, match="rejected this recording") as exc:
        await _transcribe(respond)
    assert calls == ["verbose_json", "json"]
    assert exc.value.status == 409


@pytest.mark.parametrize(
    ("status", "expected"), [(403, 409), (404, 409), (415, 409), (503, 502)]
)
async def test_other_refusals_are_not_retried(status: int, expected: int) -> None:
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(status)

    with pytest.raises(VoiceProviderError) as exc:
        await _transcribe(respond)
    assert calls == ["POST"]
    assert exc.value.status == expected


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["text"]),
        httpx.Response(200, json={"text": None}),
    ],
)
async def test_answers_without_a_transcript_are_refused(
    response: httpx.Response,
) -> None:
    with pytest.raises(VoiceProviderError, match="returned no transcript") as exc:
        await _transcribe(lambda request: response)
    assert exc.value.status == 502


async def test_unreachable_provider_is_a_safe_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret host detail")

    with pytest.raises(VoiceProviderError, match="could not be reached") as exc:
        await _transcribe(refuse)
    assert "secret" not in str(exc.value)


async def test_unsupported_recording_format_is_refused_before_any_request() -> None:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"text": ""})

    with pytest.raises(ValueError, match="Unsupported recording format"):
        await _transcribe(respond, mime_type="video/mp4")
    assert calls == []


async def test_slow_transcription_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(*_args: object) -> dict[str, Any]:
        await asyncio.sleep(1)
        return {}

    real_wait_for = asyncio.wait_for

    async def short_wait(awaitable: Any, **options: float) -> Any:
        assert options == {"timeout": 180}
        return await real_wait_for(awaitable, 0.01)

    provider = VoiceProvider()
    monkeypatch.setattr(provider, "_transcribe", slow)
    monkeypatch.setattr(voice_provider.asyncio, "wait_for", short_wait)
    with pytest.raises(VoiceProviderError, match="timed out") as exc:
        await provider.transcribe(OPENROUTER, "m", b"a", "audio/wav")
    assert exc.value.status == 504


@pytest.mark.parametrize("body", [[], {"data": None}, {"data": []}])
async def test_malformed_catalog_has_safe_fallback(body: object) -> None:
    """A catalog outage or shape change must not prevent custom model selection."""
    models = await _models(lambda request: httpx.Response(200, json=body))
    assert models[0]["id"] == "openrouter/elevenlabs/scribe-v2"


async def test_catalog_lists_named_speech_models_and_is_cached() -> None:
    seen: list[httpx.Request] = []
    body = {
        "data": [
            {"id": "openai/whisper", "name": "Whisper"},
            {"id": "acme/stt"},
            {"id": 3, "name": "no id"},
            "junk",
        ]
    }

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    expected = [
        {"id": "openrouter/openai/whisper", "name": "Whisper"},
        {"id": "openrouter/acme/stt", "name": "acme/stt"},
    ]
    assert await _models(respond) == expected
    assert await _models(respond) == expected
    assert len(seen) == 1
    assert seen[0].url.params["output_modalities"] == "transcription"
    assert str(seen[0].url).startswith("https://openrouter.ai/api/v1/models?")


async def test_catalog_is_bounded_to_250_models() -> None:
    body = {"data": [{"id": f"m/{index}"} for index in range(300)]}
    models = await _models(lambda request: httpx.Response(200, json=body))
    assert len(models) == 250


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(503, json={"data": [{"id": "x/y"}]}),
        lambda request: httpx.Response(200, text="<html>"),
    ],
)
async def test_unavailable_catalog_offers_the_fallback_models(
    handler: Handler,
) -> None:
    models = await _models(handler)
    assert [item["id"] for item in models] == [
        "openrouter/elevenlabs/scribe-v2",
        "openrouter/openai/whisper-large-v3",
    ]


async def test_unreachable_catalog_offers_the_fallback_models() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert len(await _models(refuse)) == 2


async def test_catalog_is_kept_five_minutes_then_fetched_again() -> None:
    calls: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"data": [{"id": f"m/{len(calls)}"}]})

    before = time.monotonic()
    assert (await _models(respond))[0]["id"] == "openrouter/m/1"
    key = "https://openrouter.ai/api/v1"
    expires, models = voice_provider._catalog[key]
    assert before + 300 <= expires <= time.monotonic() + 300
    voice_provider._catalog[key] = (time.monotonic() - 0.001, models)
    assert (await _models(respond))[0]["id"] == "openrouter/m/2"


async def test_compatible_services_offer_whisper_without_a_catalog() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no catalog request")

    assert await _models(fail, COMPATIBLE) == [
        {"id": "openai-compatible/whisper-1", "name": "Whisper"}
    ]
