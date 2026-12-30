"""Recordings: timeline validation and agent-readable artifacts."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from django.test import Client
from pydantic import ValidationError

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.voice.recording_timeline import render_recording_timeline
from apps.harness.voice.schemas import (
    MAX_AUDIO_BYTES,
    MAX_DURATION_MS,
    VoiceConfig,
    VoiceRecordingIn,
    VoiceTranscribeIn,
)
from apps.harness.voice.service import VoiceService, validate_recording
from common.utils import hash_token
from tests.apps.harness.voice.voice_fixtures import Recording, ScriptedVoiceProvider


def test_ten_minute_recording_and_limits(ten_minute_recording: Recording) -> None:
    """Audio, speech, frame and pointer timelines all accept the same duration."""
    config = VoiceConfig(available=True)
    assert config.max_duration_ms == 600_000
    assert config.max_audio_bytes == 8 * 1024 * 1024
    validate_recording(VoiceRecordingIn(**ten_minute_recording))
    ten_minute_recording["duration_ms"] += 1
    with pytest.raises(ValidationError):
        VoiceRecordingIn(**ten_minute_recording)


async def test_audio_over_byte_limit_never_reaches_provider() -> None:
    """Base64 padding can fit the string bound while decoded audio is too large."""
    provider = ScriptedVoiceProvider()
    with pytest.raises(ValueError, match="audio size limit"):
        await VoiceService(provider).transcribe(
            uuid.uuid4(),
            1,
            VoiceTranscribeIn(
                audio_base64=base64.b64encode(b"a" * (MAX_AUDIO_BYTES + 1)).decode(),
                mime_type="audio/webm",
                duration_ms=MAX_DURATION_MS,
            ),
        )
    assert not provider.calls


@pytest.mark.parametrize(
    "path",
    [
        "/workspace/../etc/passwd",
        "/etc/passwd",
        "/workspace/a/../../x",
        "/workspace/a\\b.png",
        "/workspace//a.png",
        "/workspace/a\n.png",
    ],
)
def test_recording_rejects_untrusted_image_paths(
    recording: Recording, path: str
) -> None:
    """No traversal, foreign paths, alternate separators or control characters."""
    recording["pointers"][0]["target"].update(kind="image", path=path)
    with pytest.raises(ValueError, match="canonical workspace paths"):
        validate_recording(VoiceRecordingIn(**recording))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("frame_path", "Invalid recording frame"),
        ("unknown_frame", "must reference a recorded frame"),
        ("future", "ordered and within the recording"),
        ("bounds", "outside the target image"),
    ],
)
def test_invalid_recording_references(
    recording: Recording, change: str, reason: str
) -> None:
    """Desktop paths and timing cannot lie outside this recording."""
    if change == "frame_path":
        recording["frames"][0]["path"] = "/workspace/foreign.jpg"
    elif change == "unknown_frame":
        recording["pointers"][0]["target"]["path"] += ".png"
    elif change == "future":
        recording["pointers"][0]["t_ms"] = 1001
    else:
        recording["pointers"][0]["x"] = -1
    with pytest.raises(ValueError, match=reason):
        validate_recording(VoiceRecordingIn(**recording))


def test_nan_coordinates_rejected(recording: Recording) -> None:
    """Non-finite coordinates must never reach agent-readable files."""
    recording["pointers"][0]["x"] = float("nan")
    with pytest.raises(ValidationError):
        VoiceRecordingIn(**recording)


async def test_save_recording_writes_completion_marker_last(
    monkeypatch, recording
) -> None:
    """Incomplete uploads never expose a completed timeline entry point."""
    accessor = SimpleNamespace(write_file=AsyncMock())
    monkeypatch.setattr(
        "apps.harness.voice.service.create_harness_accessor",
        AsyncMock(return_value=accessor),
    )
    result = await VoiceService().save_recording(
        uuid.uuid4(), VoiceRecordingIn(**recording)
    )
    calls = accessor.write_file.call_args_list
    assert [call.args[0].rsplit("/", 1)[-1] for call in calls] == [
        "transcript.json",
        "pointer.json",
        "metadata.json",
        "timeline.md",
    ]
    assert result == calls[-1].args[0]
    assert json.loads(calls[1].args[1])["coordinate_space"] == "original-image-pixels"
    assert json.loads(calls[1].args[1])["unchanged_positions_omitted"] is True
    metadata = json.loads(calls[2].args[1])
    assert metadata["timeline_path"] == result
    timeline = calls[-1].args[1].decode()
    assert timeline.startswith("# Pointing recording")
    assert '- 00:00.0  said (00:00.0\u201300:00.8)  "Change this."' in timeline
    assert "- 00:00.5  click  at 100,50 on frames/000001.jpg" in timeline


async def test_app_recording_timeline_and_events(monkeypatch, app_recording) -> None:
    """Agents get every phrase with timestamps next to taps, screens and logs."""
    accessor = SimpleNamespace(write_file=AsyncMock())
    monkeypatch.setattr(
        "apps.harness.voice.service.create_harness_accessor",
        AsyncMock(return_value=accessor),
    )
    result = await VoiceService().save_recording(
        uuid.uuid4(), VoiceRecordingIn(**app_recording)
    )
    written = {
        call.args[0].rsplit("/", 1)[-1]: call.args[1]
        for call in accessor.write_file.call_args_list
    }
    assert list(written) == [
        "transcript.json",
        "pointer.json",
        "events.json",
        "metadata.json",
        "timeline.md",
    ]
    assert result.endswith("/timeline.md")
    assert json.loads(written["events.json"])["events"][1]["status"] == 500
    assert json.loads(written["metadata.json"])["app"]["name"] == "Todo Demo"
    lines = written["timeline.md"].decode().splitlines()
    assert lines[0] == "# App recording: Todo Demo 1.0.2 (Android)"
    timeline = lines[lines.index("## Timeline") + 2 :]
    assert timeline == [
        "- 00:00.0  screen  frames/000000.jpg  shows: Todos · Buy milk · Add",
        '- 00:00.2  said (00:00.2\u201300:01.8)  "Make this button green."',
        (
            '- 00:00.9  point  button "Add" (testID add-button)  at 270,980 on '
            "frames/000000.jpg"
        ),
        '- 00:02.1  said (00:02.1\u201300:03.5)  "Nothing happens here."',
        "- 00:02.4  screen  frames/000001.jpg  shows: Todos · Profile",
        (
            '- 00:02.5  tap  text "Profile" (not tappable)  at 120,410 on '
            "frames/000001.jpg"
        ),
        "- 00:02.5  app log (warn)  No handler",
        "- 00:02.7  request  GET http://api.opencuria.local:8080/todos → 500 (120 ms)",
    ]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("unknown_frame", "must reference a recorded frame"),
        ("bounds", "Element bounds fall outside"),
        ("late_event", "App events must lie within"),
    ],
)
def test_invalid_app_recordings(
    app_recording: Recording, change: str, reason: str
) -> None:
    """App pointers stay on recorded frames and events inside the recording."""
    if change == "unknown_frame":
        app_recording["pointers"][0]["target"]["path"] += ".png"
    elif change == "bounds":
        app_recording["pointers"][0]["element"]["bounds"] = [500, 950, 140, 60]
    else:
        app_recording["events"][0]["t_ms"] = 4001
    with pytest.raises(ValueError, match=reason):
        validate_recording(VoiceRecordingIn(**app_recording))


async def test_shown_images_and_files_timeline(monkeypatch, shown_recording) -> None:
    """Images keep their pixels, files their lines; no frame is needed."""
    accessor = SimpleNamespace(write_file=AsyncMock())
    monkeypatch.setattr(
        "apps.harness.voice.service.create_harness_accessor",
        AsyncMock(return_value=accessor),
    )
    await VoiceService().save_recording(
        uuid.uuid4(), VoiceRecordingIn(**shown_recording)
    )
    written = {
        call.args[0].rsplit("/", 1)[-1]: call.args[1]
        for call in accessor.write_file.call_args_list
    }
    pointer = json.loads(written["pointer.json"])
    assert pointer["file_coordinates"] == "zero-based-column-and-line"
    assert pointer["views"][1]["region"] == [400, 0, 800, 400]
    lines = written["timeline.md"].decode().splitlines()
    assert lines[0] == "# Pointing recording"
    timeline = lines[lines.index("## Timeline") + 2 :]
    assert timeline == [
        "- 00:00.1  view  /workspace/screens/login.png (1600\u00d7800)",
        '- 00:00.3  said (00:00.3\u201300:02.0)  "This button is too small."',
        (
            "- 00:00.6  point and drag  at 610,220 on /workspace/screens/login.png "
            "to 905,262"
        ),
        (
            "- 00:01.5  view  /workspace/screens/login.png (1600\u00d7800), visible 400,0 "
            "800\u00d7400"
        ),
        "- 00:03.0  closed  /workspace/screens/login.png",
        "- 00:03.2  view  /workspace/src/cart.ts  lines 41\u201376 of 120",
        '- 00:05.2  said (00:05.2\u201300:07.0)  "And this line is wrong."',
        (
            '- 00:05.6  tap  line 52 of /workspace/src/cart.ts  "return items.reduce'
            '(sum, 0);"'
        ),
        (
            "- 00:06.0  point and drag  line 52, column 5 of /workspace/src/cart.ts "
            'to line 55  "return items.reduce(sum, 0);"'
        ),
        (
            "- 00:08.0  view  /workspace/README.md  around lines 11\u201330 of 120 "
            "(rendered preview)"
        ),
    ]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("order", "Views must be ordered"),
        ("app_view", "Views show images or files"),
        ("outside", "View region falls outside"),
        ("region_without_target", "A view region requires a target"),
        ("path", "canonical workspace paths"),
    ],
)
def test_invalid_views(shown_recording: Recording, change: str, reason: str) -> None:
    """Views are ordered, show workspace images or files and stay inside them."""
    views = shown_recording["views"]
    if change == "order":
        views[1]["t_ms"] = 50
    elif change == "app_view":
        views[0]["target"] = {**views[0]["target"], "kind": "app"}
    elif change == "outside":
        views[3]["region"] = [0, 100, 58, 21]
    elif change == "region_without_target":
        views[2]["region"] = [0, 0, 1, 1]
    else:
        views[3]["target"]["path"] = "/workspace/../etc/passwd"
    with pytest.raises(ValueError, match=reason):
        validate_recording(VoiceRecordingIn(**shown_recording))


@pytest.mark.django_db(transaction=True)
def test_fractional_app_recording_times_are_saved_whole(
    harness_workspace, monkeypatch, app_recording
) -> None:
    """iOS reports sub-millisecond times; the API stores whole milliseconds."""
    app_recording["app"]["platform"] = "ios"
    app_recording["frames"][1]["t_ms"] = 2399.6
    app_recording["pointers"][0]["t_ms"] = 900.4
    app_recording["pointers"][1]["t_ms"] = 1000.25
    app_recording["events"][0]["t_ms"] = 2550.7
    service = SimpleNamespace(save_recording=AsyncMock(return_value="/workspace/t.md"))
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    token = "voice-fractional-key"
    APIKey.objects.create(
        user=harness_workspace.created_by,
        name="voice",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[
            APIKeyPermission.HARNESS_RUN.value,
            APIKeyPermission.TERMINAL_ACCESS.value,
        ],
    )
    response = Client().post(
        f"/api/v1/workspaces/{harness_workspace.id}/voice/recordings/",
        data=json.dumps(app_recording),
        content_type="application/json",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.organization_id),
    )
    assert response.status_code == 200, response.content
    payload = service.save_recording.await_args.args[1]
    assert [frame.t_ms for frame in payload.frames] == [0, 2400]
    assert [pointer.t_ms for pointer in payload.pointers] == [900, 1000, 2500, 2600]
    assert [event.t_ms for event in payload.events] == [2551, 2700]
    validate_recording(payload)


SAVED_AT = datetime(2026, 5, 1, 9, 30, tzinfo=UTC)


def _timeline(recording: Recording) -> list[str]:
    """The timeline entries render_recording_timeline writes for *recording*."""
    root = f"/workspace/.opencuria/recordings/{recording['recording_id']}"
    lines = render_recording_timeline(
        VoiceRecordingIn(**recording), root, SAVED_AT
    ).splitlines()
    return lines[lines.index("## Timeline") + 2 :]


def _finger(
    recording: Recording, mode: str, t_ms: int, event: str, x: float, y: float
) -> dict[str, object]:
    frame = recording["frames"][0]["path"]
    return {
        "t_ms": t_ms,
        "event": event,
        "x": x,
        "y": y,
        "mode": mode,
        "target": {"kind": "app", "path": frame, "width": 540, "height": 1200},
    }


@pytest.mark.parametrize(
    ("mode", "end", "line"),
    [
        ("use", (100, 110, 120), "tap  at 100,100 on frames/000001.jpg"),
        ("use", (700, 110, 120), "long press  at 100,100 on frames/000001.jpg"),
        ("use", (200, 100, 124), "swipe  at 100,100 on frames/000001.jpg to 100,124"),
        ("point", (200, 110, 120), "point  at 100,100 on frames/000001.jpg"),
        (
            "point",
            (200, 124, 100),
            "point and drag  at 100,100 on frames/000001.jpg to 124,100",
        ),
    ],
)
def test_finger_presses_are_named_by_movement_and_duration(
    recording: Recording, mode: str, end: tuple[int, float, float], line: str
) -> None:
    t_up, x, y = end
    recording["segments"] = []
    recording["text"] = ""
    recording["pointers"] = [
        _finger(recording, mode, 100, "down", 100, 100),
        _finger(recording, mode, 100 + t_up, "up", x, y),
    ]

    assert _timeline(recording)[1:] == [f"- 00:00.1  {line}"]


def test_a_hovering_mouse_is_thinned_to_one_line_per_second(
    recording: Recording,
) -> None:
    target = recording["pointers"][0]["target"]
    recording["segments"] = []
    recording["text"] = ""
    recording["duration_ms"] = 3000
    recording["pointers"] = [
        {"t_ms": t_ms, "event": event, "x": 10 + t_ms / 100, "y": 20, "target": target}
        for t_ms, event in [
            (0, "move"),
            (300, "move"),
            (1100, "move"),
            (1500, "down"),
            (1600, "up"),
            (2000, "leave"),
        ]
    ]

    assert _timeline(recording) == [
        "- 00:00.0  desktop frame  frames/000001.jpg",
        "- 00:00.0  pointer  at 10,20 on frames/000001.jpg",
        "- 00:01.1  pointer  at 21,20 on frames/000001.jpg",
        "- 00:01.5  click  at 25,20 on frames/000001.jpg",
        "- 00:01.6  release  at 26,20 on frames/000001.jpg",
        "- 00:02.0  pointer left the image/desktop",
    ]


def test_the_header_names_a_pointing_recording_and_its_timing(
    recording: Recording,
) -> None:
    recording["timing"] = "approximate"
    root = f"/workspace/.opencuria/recordings/{recording['recording_id']}"

    text = render_recording_timeline(VoiceRecordingIn(**recording), root, SAVED_AT)

    assert text.splitlines()[:3] == [
        "# Pointing recording",
        "",
        (
            "Saved 2026-05-01 09:30 UTC · length 0:01 · approximate speech timing "
            "(the speech model returned none)."
        ),
    ]
    assert "Desktop coordinates are pixels" in text
    assert "`transcript.json`, `pointer.json`, `metadata.json` next" in text


def test_the_header_of_an_app_recording_lists_its_events_file(
    app_recording: Recording,
) -> None:
    """The app's metadata goes to events.json even without app events."""
    app_recording["events"] = []
    root = f"/workspace/.opencuria/recordings/{app_recording['recording_id']}"

    text = render_recording_timeline(VoiceRecordingIn(**app_recording), root, SAVED_AT)

    assert "speech timing from the speech model" in text
    assert "Screen coordinates are pixels" in text
    assert "`pointer.json`, `events.json`, `metadata.json` next" in text


def test_frames_of_an_app_tell_what_they_cannot_show(
    app_recording: Recording,
) -> None:
    """Agents learn that a keyboard or system screen is missing in a picture."""
    first, second = app_recording["frames"]
    first["covered_by"] = ["system", "keyboard"]
    second["covered_by"] = ["hologram"]
    root = f"/workspace/.opencuria/recordings/{app_recording['recording_id']}"

    text = render_recording_timeline(VoiceRecordingIn(**app_recording), root, SAVED_AT)

    screens = [line for line in text.splitlines() if "  screen  " in line]
    assert screens == [
        (
            "- 00:00.0  screen  frames/000000.jpg  shows: Todos · Buy milk · Add  "
            "not in the picture: a screen of the system or another app that covered "
            "it, e.g. a permission dialog, photo picker or share sheet and the open "
            "keyboard"
        ),
        # A newer client's cover this backend does not know stays unmentioned.
        "- 00:02.4  screen  frames/000001.jpg  shows: Todos · Profile",
    ]


async def test_preview_recording_timeline_names_pages_and_selectors(
    monkeypatch, preview_recording
) -> None:
    """Web previews record pages, clicks with selectors, logs and requests."""
    accessor = SimpleNamespace(write_file=AsyncMock())
    monkeypatch.setattr(
        "apps.harness.voice.service.create_harness_accessor",
        AsyncMock(return_value=accessor),
    )
    await VoiceService().save_recording(
        uuid.uuid4(), VoiceRecordingIn(**preview_recording)
    )
    written = {
        call.args[0].rsplit("/", 1)[-1]: call.args[1]
        for call in accessor.write_file.call_args_list
    }
    assert "events.json" in written
    assert json.loads(written["metadata.json"])["preview"]["name"] == "web"
    lines = written["timeline.md"].decode().splitlines()
    assert lines[0] == "# Web preview recording: web (https://k3x7.preview.oc.test/)"
    assert lines[3].startswith(
        "Times are minutes:seconds from the start of the recording. Page "
        "coordinates are CSS pixels"
    )
    assert "preview_show takes the selectors" in lines[3]
    assert "Frames" not in lines[3]
    assert "Desktop" not in lines[3]
    button = 'button "Add" (testID add, selector [data-testid="add"])'
    timeline = lines[lines.index("## Timeline") + 2 :]
    assert timeline == [
        '- 00:00.1  page  /todos  "My todos"  shows: Todos · Add',
        '- 00:00.3  said (00:00.3\u201300:01.9)  "This button does nothing."',
        f"- 00:00.5  pointer  {button}  at 60,90 on /todos",
        f"- 00:00.9  click  {button}  at 61,91 on /todos",
        "- 00:00.9  request  POST /api/todos → 500 (30 ms)",
        "- 00:00.9  app error  TypeError: x is undefined",
        f"- 00:01.0  release  {button}  at 61,91 on /todos",
        "- 00:01.5  pointer left the page",
    ]


def test_page_elements_that_take_no_clicks_say_so(preview_recording: Recording):
    preview_recording["pointers"][0]["element"] = {
        "role": "h1",
        "text": "Todos",
        "interactive": False,
    }
    rendered = render_recording_timeline(
        VoiceRecordingIn(**preview_recording), "/workspace/r", datetime.now(UTC)
    )
    assert 'pointer  h1 "Todos" (not clickable)  at 60,90 on /todos' in rendered


@pytest.mark.parametrize(
    ("path", "valid"),
    [("/todos?filter=open", True), ("//evil.test", False), ("todos", False)],
)
def test_page_targets_name_paths_of_the_preview(
    preview_recording: Recording, path: str, valid: bool
) -> None:
    preview_recording["pointers"][0]["target"]["path"] = path
    if valid:
        validate_recording(VoiceRecordingIn(**preview_recording))
        return
    with pytest.raises(ValueError, match="path of the preview"):
        validate_recording(VoiceRecordingIn(**preview_recording))
