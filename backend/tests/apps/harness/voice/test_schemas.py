"""Tests for the bounded dictation and pointing recording contracts."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from apps.harness.voice.schemas import (
    MAX_AUDIO_BASE64_LENGTH,
    MAX_AUDIO_BYTES,
    MAX_DURATION_MS,
    MAX_SHORT_TEXT,
    VoiceAppEvent,
    VoiceConfig,
    VoiceElement,
    VoiceFrame,
    VoicePointer,
    VoiceRecordingIn,
    VoiceSegment,
    VoiceTarget,
    VoiceTranscribeIn,
)


def _manifest(**changes: Any) -> dict[str, Any]:
    return {
        "recording_id": str(uuid.uuid4()),
        "duration_ms": 1000,
        "text": "Change this.",
        "timing": "provider",
        "segments": [],
        "pointers": [],
        "frames": [],
        **changes,
    }


def test_audio_limits_fit_ten_minutes_of_base64_audio() -> None:
    assert MAX_AUDIO_BASE64_LENGTH >= MAX_AUDIO_BYTES * 4 / 3
    assert MAX_AUDIO_BASE64_LENGTH % 4 == 0
    config = VoiceConfig(available=False)
    assert (config.max_duration_ms, config.max_audio_bytes) == (
        MAX_DURATION_MS,
        MAX_AUDIO_BYTES,
    )
    assert config.models == []


@pytest.mark.parametrize(
    "changes",
    [
        {"audio_base64": ""},
        {"audio_base64": "A" * (MAX_AUDIO_BASE64_LENGTH + 1)},
        {"duration_ms": 0},
        {"duration_ms": MAX_DURATION_MS + 1},
        {"mime_type": "a" * 101},
    ],
)
def test_transcription_input_is_bounded(changes: dict[str, Any]) -> None:
    payload = {"audio_base64": "AAAA", "mime_type": "audio/webm", "duration_ms": 1}
    VoiceTranscribeIn.model_validate(payload)
    with pytest.raises(ValidationError):
        VoiceTranscribeIn.model_validate({**payload, **changes})


def test_segments_may_not_end_before_they_start() -> None:
    assert VoiceSegment(start_ms=5, end_ms=5, text="a").raw_text == ""
    with pytest.raises(ValidationError, match="Segment end precedes start"):
        VoiceSegment(start_ms=6, end_ms=5, text="a")


@pytest.mark.parametrize(("value", "expected"), [(10.4, 10), (10.6, 11), (7, 7)])
def test_recording_times_round_fractional_milliseconds(
    value: float, expected: int
) -> None:
    assert (
        VoicePointer.model_validate({"t_ms": value, "event": "move"}).t_ms == expected
    )


@pytest.mark.parametrize(
    "value", [-1, MAX_DURATION_MS + 1, float("nan"), float("inf"), "soon", 1.5e9]
)
def test_recording_times_refuse_values_outside_the_recording(value: object) -> None:
    with pytest.raises(ValidationError):
        VoiceFrame.model_validate({"t_ms": value, "path": "/workspace/f.jpg"})


@pytest.mark.parametrize("coordinate", [float("nan"), float("inf")])
def test_pointer_coordinates_must_be_finite(coordinate: float) -> None:
    with pytest.raises(ValidationError):
        VoicePointer.model_validate({"t_ms": 1, "event": "down", "x": coordinate})


def test_images_and_frames_stay_within_32768_pixels_but_files_may_be_larger() -> None:
    VoiceTarget(kind="desktop", path="f.jpg", width=32768, height=1)
    with pytest.raises(ValidationError, match="Target is too large"):
        VoiceTarget(kind="app", path="f.jpg", width=10, height=32769)
    with pytest.raises(ValidationError, match="Target is too large"):
        VoiceTarget(kind="image", path="a.png", width=32769, height=10)
    file = VoiceTarget(kind="file", path="a.txt", width=1_000_000, height=1_000_000)
    assert file.width == 1_000_000
    with pytest.raises(ValidationError):
        VoiceTarget(kind="file", path="a.txt", width=1_000_001, height=1)


def test_element_bounds_are_non_negative() -> None:
    assert VoiceElement(bounds=(0, 0, 10, 10)).bounds == (0, 0, 10, 10)
    assert VoiceElement().bounds is None
    with pytest.raises(ValidationError, match="non-negative"):
        VoiceElement(bounds=(0, -1, 10, 10))


def test_frame_texts_are_short_and_few() -> None:
    VoiceFrame(t_ms=0, path="f.jpg", texts=["a" * MAX_SHORT_TEXT] * 40)
    with pytest.raises(ValidationError, match="Frame texts are too long"):
        VoiceFrame(t_ms=0, path="f.jpg", texts=["a" * (MAX_SHORT_TEXT + 1)])
    with pytest.raises(ValidationError):
        VoiceFrame(t_ms=0, path="f.jpg", texts=["a"] * 41)


def test_frame_covers_may_be_new_but_stay_short_and_few() -> None:
    assert VoiceFrame(t_ms=0, path="f.jpg").covered_by == []
    VoiceFrame(t_ms=0, path="f.jpg", covered_by=["keyboard", "hologram"])
    with pytest.raises(ValidationError, match="Frame texts are too long"):
        VoiceFrame(t_ms=0, path="f.jpg", covered_by=["a" * (MAX_SHORT_TEXT + 1)])
    with pytest.raises(ValidationError):
        VoiceFrame(t_ms=0, path="f.jpg", covered_by=["keyboard"] * 9)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": 1000},
        {"duration_ms": MAX_DURATION_MS * 10 + 1},
        {"kind": "trace"},
        {"level": "fatal"},
        {"method": "M" * 13},
    ],
)
def test_app_events_are_bounded(changes: dict[str, Any]) -> None:
    event = {"t_ms": 1, "kind": "network", "status": 999, "method": "GET"}
    VoiceAppEvent.model_validate(event)
    with pytest.raises(ValidationError):
        VoiceAppEvent.model_validate({**event, **changes})


def test_recording_manifest_defaults_and_bounds() -> None:
    manifest = VoiceRecordingIn.model_validate(_manifest())
    assert (manifest.views, manifest.events, manifest.app) == ([], [], None)
    with pytest.raises(ValidationError):
        VoiceRecordingIn.model_validate(
            _manifest(frames=[{"t_ms": 0, "path": "f"}] * 1202)
        )
    with pytest.raises(ValidationError):
        VoiceRecordingIn.model_validate(_manifest(timing="guessed"))
    with pytest.raises(ValidationError):
        VoiceRecordingIn.model_validate(
            _manifest(app={"app_id": "a", "name": "n", "platform": "web"})
        )
