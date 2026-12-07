"""Tests for validated computer-use recording references and bounded task output."""

from __future__ import annotations

import pytest

from apps.harness.computer_use.recordings import (
    append_video_to_output,
    extract_recording_path,
    is_valid_recording_path,
    truncate_task_output,
)

RECORDING = "/workspace/.opencuria/computeruse/run-1/screen.mp4"


@pytest.mark.parametrize(
    "path",
    [
        RECORDING,
        f"  {RECORDING}  ",
        "/workspace/.opencuria/computeruse/r.2_x-3/a/b/clip.MP4",
    ],
)
def test_canonical_recordings_are_trusted(path) -> None:
    assert is_valid_recording_path(path)


@pytest.mark.parametrize(
    "path",
    [
        None,
        42,
        "/workspace/.opencuria/computeruse/run-1/screen.mov",
        "/workspace/notes/screen.mp4",
        "/etc/computeruse/run-1/screen.mp4",
        "https://example.test/workspace/.opencuria/computeruse/r/a.mp4",
        "/workspace/.opencuria/computeruse/screen.mp4",
        "/workspace/.opencuria/computeruse/-run/screen.mp4",
        "/workspace/.opencuria/computeruse/.hidden/screen.mp4",
        "/workspace/.opencuria/computeruse/run-1/../other/screen.mp4",
        "/workspace/.opencuria/computeruse/run-1/./screen.mp4",
        "/workspace/.opencuria/computeruse/run-1//screen.mp4",
        "/workspace/.opencuria/computeruse/run-1/a\\b.mp4",
        "/workspace/.opencuria/computeruse/run-1/a\nb.mp4",
        "/workspace/.opencuria/computeruse/run-1/a\x00.mp4",
        "/workspace/.opencuria/computeruse/run 1/screen.mp4",
    ],
)
def test_anything_else_is_refused(path) -> None:
    assert not is_valid_recording_path(path)


def test_the_embed_is_appended_once() -> None:
    once = append_video_to_output("Done.  ", RECORDING)
    assert once == f"Done.\n\n![Computer use]({RECORDING})"
    assert append_video_to_output(once, RECORDING) == once
    assert append_video_to_output("", RECORDING).startswith("\n\n![Computer use]")


def test_only_validated_embeds_are_extracted() -> None:
    assert extract_recording_path(f"x ![Computer use]( {RECORDING} ) y") == RECORDING
    assert extract_recording_path("![Computer use](/etc/passwd.mp4)") is None
    assert extract_recording_path("no video") is None
    assert extract_recording_path("") is None


def test_short_output_is_kept_and_long_output_truncated_as_text() -> None:
    assert truncate_task_output("short", None, 100) == ("short", False)
    text, truncated = truncate_task_output("x" * 500, None, 100)
    assert truncated is True
    assert text.startswith("x" * 60)
    assert text.endswith("\n…[truncated 500 chars total]")
    assert len(text) <= 100


def test_a_recorded_video_survives_truncation() -> None:
    output = append_video_to_output("y" * 500, RECORDING)
    text, truncated = truncate_task_output(output, RECORDING, 200)
    assert truncated is True
    assert text.endswith(f"\n\n![Computer use]({RECORDING})")
    assert "…[truncated 500 chars total]" in text
    kept, cut = truncate_task_output(output, RECORDING, 10_000)
    assert (kept, cut) == (output, False)


def test_a_video_in_the_middle_is_kept_with_its_trailer() -> None:
    marker = f"![Computer use]({RECORDING})"
    output = "z" * 300 + "\n" + marker + "\nafter"
    text, truncated = truncate_task_output(output, RECORDING, 150)
    assert truncated is True
    assert text.endswith(marker + "\nafter")


@pytest.mark.parametrize(
    "recording", ["/etc/passwd.mp4", "/workspace/.opencuria/computeruse/r/other.mp4"]
)
def test_videos_are_never_invented(recording) -> None:
    """An invalid path, or one not embedded in the output, adds no video line."""
    text, truncated = truncate_task_output("w" * 500, recording, 100)
    assert truncated is True
    assert "Computer use" not in text


def test_an_embedded_invalid_recording_is_not_preserved() -> None:
    marker = "![Computer use](/etc/passwd.mp4)"
    text, truncated = truncate_task_output("w" * 500 + marker, "/etc/passwd.mp4", 100)
    assert truncated is True
    assert marker not in text


def test_the_video_line_counts_against_the_bound() -> None:
    output = append_video_to_output("y" * 190, RECORDING)
    text, truncated = truncate_task_output(output, RECORDING, 200)
    assert truncated is True
    assert len(text) <= 200
