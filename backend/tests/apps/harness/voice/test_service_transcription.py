"""Transcription: provider calls, cleanup edits and honest speech timing."""

from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from apps.harness.providers.base import Delta
from apps.harness.voice.provider import VoiceAccount, VoiceProvider, VoiceProviderError
from apps.harness.voice.schemas import (
    VoiceSegment,
    VoiceTranscribeIn,
)
from apps.harness.voice.service import VoiceService, _transcript_segments
from tests.apps.harness.voice.voice_fixtures import ScriptedVoiceProvider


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

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await VoiceProvider(client).transcribe(
            VoiceAccount("openrouter", "secret"),
            "test",
            b"audio",
            "audio/webm;codecs=opus",
        )
    assert result == {"text": "hello"}
    assert len(requests) == 2
    assert "timestamp_granularities" not in requests[-1]
    assert requests[-1]["input_audio"]["format"] == "webm"


@pytest.mark.parametrize(("status", "expected"), [(401, 409), (429, 429), (500, 502)])
async def test_provider_errors_redact_body(status: int, expected: int) -> None:
    """Upstream bodies may contain secrets and must never escape through REST."""
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(status, text="SECRET API KEY")
        )
    ) as client:
        with pytest.raises(VoiceProviderError) as exc:
            await VoiceProvider(client).transcribe(
                VoiceAccount("openrouter", "secret"), "test", b"audio", "audio/wav"
            )
    assert exc.value.status == expected
    assert "SECRET" not in str(exc.value)


async def test_provider_timeout() -> None:
    """Timeout errors keep raw request data private."""

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        with pytest.raises(VoiceProviderError) as exc:
            await VoiceProvider(client).transcribe(
                VoiceAccount("openrouter", "secret"), "test", b"audio", "audio/wav"
            )
    assert exc.value.status == 504
    assert "secret" not in str(exc.value)


async def test_cleanup_has_no_tools_and_edits_complete_dictation(monkeypatch) -> None:
    """The editing call cannot execute speech or lose its phrase alignment."""

    async def stream(model, messages, tools, opts):
        assert tools == []
        assert model == "small"
        assert json.loads(messages[-1].content) == ["äh change this", "um"]
        yield Delta(text='{"text":"Change this."}')

    resolver = SimpleNamespace(
        prepare_adapters=lambda: None,
        resolve=lambda model: SimpleNamespace(
            model_id="small", adapter=SimpleNamespace(chat_stream=stream)
        ),
    )
    monkeypatch.setattr(
        "apps.harness.voice.service.ProviderConfigService.build_resolver",
        lambda *args, **kwargs: resolver,
    )
    result = await VoiceService()._clean(
        uuid.uuid4(),
        1,
        "small",
        "",
        [
            VoiceSegment(start_ms=50, end_ms=500, text="äh change this"),
            VoiceSegment(start_ms=600, end_ms=900, text="um"),
        ],
    )
    assert result == "Change this."


async def test_cleanup_programming_errors_are_not_hidden(monkeypatch) -> None:
    """Only cleanup failures keep the transcript; a bug fails the request."""
    service = VoiceService(ScriptedVoiceProvider({"text": "original"}))
    monkeypatch.setattr(
        service,
        "_accounts",
        lambda *args: {"openrouter": VoiceAccount("openrouter", "secret")},
    )
    monkeypatch.setattr(service, "_cleanup_model", lambda *args: ("small", ""))
    monkeypatch.setattr(service, "_speech_model", lambda *args: "openrouter/test")
    monkeypatch.setattr(service, "_clean", AsyncMock(side_effect=TypeError("bug")))
    with pytest.raises(TypeError, match="bug"):
        await service.transcribe(
            uuid.uuid4(),
            1,
            VoiceTranscribeIn(
                audio_base64=base64.b64encode(b"audio").decode(),
                mime_type="audio/webm",
                duration_ms=1000,
            ),
        )


async def test_cleanup_failure_keeps_transcript(monkeypatch) -> None:
    """An editing outage must not discard a successful transcript."""
    service = VoiceService(ScriptedVoiceProvider({"text": "original"}))
    monkeypatch.setattr(
        service,
        "_accounts",
        lambda *args: {"openrouter": VoiceAccount("openrouter", "secret")},
    )
    monkeypatch.setattr(service, "_cleanup_model", lambda *args: ("small", ""))
    monkeypatch.setattr(service, "_speech_model", lambda *args: "openrouter/test")
    monkeypatch.setattr(
        service, "_clean", AsyncMock(side_effect=RuntimeError("outage"))
    )
    response = await service.transcribe(
        uuid.uuid4(),
        1,
        VoiceTranscribeIn(
            audio_base64=base64.b64encode(b"audio").decode(),
            mime_type="audio/webm",
            duration_ms=1000,
        ),
    )
    assert response.text == "original"
    assert response.speech_model == "openrouter/test"
    assert response.cleanup_model == "small"
    assert response.cleanup_warning
    assert response.timing == "approximate"


@pytest.mark.parametrize("body", [[], {"data": None}, {"data": []}])
async def test_malformed_catalog_has_safe_fallback(body) -> None:
    """A catalog outage or shape change must not prevent custom model selection."""
    from apps.harness.voice.provider import _catalog

    _catalog.clear()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    ) as client:
        models = await VoiceProvider(client).models(
            VoiceAccount("openrouter", "secret")
        )
    assert models[0]["id"] == "openrouter/elevenlabs/scribe-v2"
    _catalog.clear()


@pytest.mark.django_db(transaction=True)
def test_cleanup_model_falls_back_to_build(organization) -> None:
    """New users need no unrelated small-model setting if Build is configured."""
    from apps.harness.contracts.agent_settings import AgentModelChoice
    from apps.harness.repositories.agent_settings import AgentConfigRepository

    AgentConfigRepository.upsert(
        organization.id, "build", AgentModelChoice("openrouter/test", "low")
    )
    assert VoiceService._cleanup_model(organization.id) == ("openrouter/test", "low")


def test_partial_provider_segments_keep_all_speech() -> None:
    """Timing metadata covering only part of a transcript cannot lose its rest."""
    segments, timing = _transcript_segments(
        {
            "text": "Change this button. Keep the colors.",
            "segments": [{"start": 0, "end": 1, "text": "Change this button."}],
        },
        3000,
    )
    assert timing == "approximate"
    assert segments[0].text == "Change this button. Keep the colors."
    assert segments[0].raw_text == segments[0].text


@pytest.mark.parametrize("punctuate_words", [True, False])
def test_word_timing_reconstructs_sentences(punctuate_words: bool) -> None:
    """Use actual first/last word times, even when punctuation is only in text."""
    raw = {
        "text": "Change this. Keep that!",
        "words": [
            {"word": "Change", "start": 0.2, "end": 0.4},
            {"word": "this." if punctuate_words else "this", "start": 0.5, "end": 0.8},
            {"word": "Keep", "start": 1.3, "end": 1.5},
            {"word": "that!" if punctuate_words else "that", "start": 1.6, "end": 1.9},
        ],
        # Sentences reconstructed from words must take precedence over phrases.
        "segments": [{"start": 0, "end": 2, "text": "Change this. Keep that!"}],
    }
    segments, timing = _transcript_segments(raw, 2500)
    assert timing == "provider"
    assert [(item.start_ms, item.end_ms, item.text) for item in segments] == [
        (200, 800, "Change this."),
        (1300, 1900, "Keep that!"),
    ]
    assert all(item.raw_text == item.text for item in segments)


@pytest.mark.parametrize(
    "words",
    [
        [{"word": "Hello", "start": 0, "end": 0.4}],
        [{"word": "Hello there.", "start": float("nan"), "end": 0.9}],
        [{"word": "Hello there.", "start": 0, "end": float("inf")}],
        [{"word": "Hello there.", "start": 0.9, "end": 0.2}],
        [{"word": "Hello there.", "start": -0.1, "end": 0.9}],
        [{"word": "Hello there.", "start": 0, "end": 1.2}],
        [{"word": None, "start": 0, "end": 0.9}],
        "unexpected shape",
    ],
)
def test_invalid_or_partial_words_fall_back_to_segments(words) -> None:
    """Malformed and incomplete words cannot lose speech or fabricate timings."""
    segments, timing = _transcript_segments(
        {
            "text": "Hello there.",
            "words": words,
            "segments": [{"start": 0.1, "end": 0.9, "text": "Hello there."}],
        },
        1000,
    )
    assert timing == "provider"
    assert [(item.start_ms, item.end_ms, item.raw_text) for item in segments] == [
        (100, 900, "Hello there.")
    ]


@pytest.mark.parametrize("silent", [True, False])
def test_confident_nonspeech_is_removed_without_text_heuristics(silent: bool) -> None:
    """Only acoustic provider metadata can suppress a hallucinated phrase."""
    raw = {
        "text": "Vielen Dank. Change this.",
        "segments": [
            {
                "start": 0,
                "end": 1,
                "text": "Vielen Dank.",
                "no_speech_prob": 0.98,
                "avg_logprob": -2 if silent else -0.1,
            },
            {
                "start": 2,
                "end": 3,
                "text": "Change this.",
                "no_speech_prob": 0.02,
                "avg_logprob": -0.1,
            },
        ],
        "words": [
            {"word": "Vielen", "start": 0.1, "end": 0.3},
            {"word": "Dank.", "start": 0.4, "end": 0.8},
            {"word": "Change", "start": 2.1, "end": 2.3},
            {"word": "this.", "start": 2.4, "end": 2.8},
        ],
    }
    segments, timing = _transcript_segments(raw, 4000)
    assert timing == "provider"
    assert [item.text for item in segments] == (
        ["Change this."] if silent else ["Vielen Dank.", "Change this."]
    )
    assert raw["text"] == "Vielen Dank. Change this."


@pytest.mark.parametrize("silent", [True, False])
def test_repeated_text_is_not_discarded_without_acoustic_evidence(silent: bool) -> None:
    """Repeated legitimate dictation and incomplete metadata remain recoverable."""
    raw = {
        "text": "Vielen Dank. Vielen Dank.",
        "segments": [
            {
                "start": 0,
                "end": 1,
                "text": "Vielen Dank.",
                "no_speech_prob": 0.98 if silent else 0.01,
                "avg_logprob": -2,
            },
        ],
    }
    segments, timing = _transcript_segments(raw, 3000)
    assert timing == "approximate"
    assert segments[0].text == raw["text"]


async def test_global_cleanup_is_independent_of_immutable_source_timing(
    monkeypatch,
) -> None:
    """Edited text may resolve corrections while ASR source words stay timed."""
    original = [
        VoiceSegment(
            start_ms=0,
            end_ms=1000,
            text="Move blue right.",
            raw_text="Move blue right.",
        ),
        VoiceSegment(
            start_ms=1500, end_ms=2300, text="No, green.", raw_text="No, green."
        ),
        VoiceSegment(start_ms=2500, end_ms=3000, text="Where?", raw_text="Where?"),
        VoiceSegment(start_ms=3500, end_ms=4000, text="Where?", raw_text="Where?"),
    ]

    async def stream(model, messages, tools, options):
        assert "Resolve explicit self-corrections" in messages[0].content
        assert "Repeated complete questions" in messages[0].content
        assert json.loads(messages[1].content) == [item.text for item in original]
        yield Delta(text='{"text":"Move green right. Where? Where?"}')

    resolver = SimpleNamespace(
        prepare_adapters=lambda: None,
        resolve=lambda model: SimpleNamespace(
            model_id="editor", adapter=SimpleNamespace(chat_stream=stream)
        ),
    )
    monkeypatch.setattr(
        "apps.harness.voice.service.ProviderConfigService.build_resolver",
        lambda *args, **kwargs: resolver,
    )
    cleaned = await VoiceService()._clean(uuid.uuid4(), 1, "editor", "", original)
    assert cleaned == "Move green right. Where? Where?"
    assert original[0].text == original[0].raw_text == "Move blue right."
    assert original[0].start_ms == 0
