"""Tests for the calls that nobody continued in a transcript of the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps.harness.engines.claude.transcript import drop_deferral
from tests.apps.harness.support.local_guest import LocalGuest

HOME = "/workspace/.opencuria/harness/claude/chat/config"
SESSION = "0c4c4b0e-9a55-4c0f-8b0e-3f6d2f4f8a11"
#: What the CLI was writing when it was killed.
TORN = b'{"type":"assistant","uuid":"9","attachment":{"type":"hook_deferred_tool"'


def _entry(uuid: str, parent: str | None, **more: Any) -> dict[str, Any]:
    return {"type": "user", "uuid": uuid, "parentUuid": parent, **more}


def _answer(uuid: str, parent: str, call: str) -> dict[str, Any]:
    content = [{"type": "tool_result", "tool_use_id": call, "content": "ok"}]
    return _entry(uuid, parent, message={"role": "user", "content": content})


def _mark(uuid: str, parent: str, call: str) -> dict[str, Any]:
    fields = {"type": "hook_deferred_tool", "toolUseID": call}
    return _entry(uuid, parent, attachment=fields) | {"type": "attachment"}


def _paused() -> list[dict[str, Any]]:
    """Return a transcript that stops at "a" and refused "b" beside it."""
    asks = [{"type": "tool_use", "id": call, "name": "Bash"} for call in ("a", "b")]
    return [
        _entry("1", None, message={"role": "user", "content": "gö"}),
        {"type": "summary", "summary": "no part of the chain"},
        _entry("2", "1", message={"role": "assistant", "content": asks}),
        _mark("3", "2", "a"),
        _answer("4", "3", "b"),
    ]


def _written(entries: list[dict[str, Any]]) -> bytes:
    lines = [json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries]
    return "".join(lines).encode()


@pytest.fixture
def guest(tmp_path: Path) -> LocalGuest:
    return LocalGuest(tmp_path / "workspace")


def _transcript(guest: LocalGuest, content: bytes, session: str = SESSION) -> Path:
    path = guest.path(f"{HOME}/projects/-workspace/{session}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


async def test_a_call_nobody_continues_loses_its_mark(guest):
    entries = [*_paused(), _entry("5", "4")]
    transcript = _transcript(guest, _written(entries) + TORN)
    await drop_deferral(guest, HOME, SESSION)
    *lines, last = transcript.read_bytes().split(b"\n")
    assert last == TORN
    left = [json.loads(line) for line in lines]
    assert [entry.get("uuid") for entry in left] == ["1", None, "2", "4", "5"]
    assert left[3] == {**entries[4], "parentUuid": "2"}
    assert [*left[:3], left[4]] == [*entries[:3], entries[5]]
    assert [path.name for path in transcript.parent.iterdir()] == [transcript.name]


async def test_marks_that_follow_each_other_all_go(guest):
    marked = [*_paused(), _mark("5", "3", "c"), _entry("6", "5")]
    transcript = _transcript(guest, _written(marked))
    await drop_deferral(guest, HOME, SESSION)
    left = [json.loads(line) for line in transcript.read_bytes().splitlines()]
    assert [entry.get("uuid") for entry in left] == ["1", None, "2", "4", "6"]
    assert left[-1]["parentUuid"] == "2"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        TORN,
        _written([*_paused(), _answer("5", "4", "a")]),
        _written(
            [
                {"type": "assistant", "message": "hook_deferred_tool"},
                {"type": "attachment", "attachment": "hook_deferred_tool"},
                {"type": "attachment", "attachment": {"type": "other"}},
                {"type": "user", "message": {"content": '"hook_deferred_tool"'}},
            ]
        )
        + b'["hook_deferred_tool"]\n',
    ],
    ids=["empty", "torn", "the call ran", "unknown shapes"],
)
async def test_everything_else_stays_as_it_is(guest, content):
    transcript = _transcript(guest, content)
    before = transcript.stat()
    await drop_deferral(guest, HOME, SESSION)
    assert transcript.read_bytes() == content
    assert transcript.stat().st_ino == before.st_ino, "it is not written again"


async def test_only_the_transcript_of_the_session_changes(guest):
    other = _transcript(guest, _written(_paused()), "another-session")
    await drop_deferral(guest, HOME, SESSION)
    assert other.read_bytes() == _written(_paused())


async def test_what_a_crash_left_behind_is_replaced_and_never_followed(guest):
    transcript = _transcript(guest, _written(_paused()))
    outside = guest.path("/workspace/outside")
    outside.write_text("keep")
    transcript.with_name(f"{transcript.name}.tmp").symlink_to(outside)
    await drop_deferral(guest, HOME, SESSION)
    assert outside.read_text() == "keep"
    assert b"hook_deferred_tool" not in transcript.read_bytes()
    assert not transcript.is_symlink()
