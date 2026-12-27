"""The program that keeps a managed Codex home inside the workspace."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from apps.harness.engines.codex.session_store import (
    OpenCalls,
    ResponseUsage,
    home_for,
    read_open_calls,
    restore_snapshot,
    state_action,
)
from apps.harness.engines.codex.state_io import MAX_STATE_BYTES
from tests.apps.harness.engines.codex.codex_fixtures import LocalAccessor, snapshot

THREAD = str(uuid.uuid4())
#: A line that names its kind outside its payload.
_RECORD = "token_usage_record"
ROLLOUT = f"sessions/2026/12/26/rollout-2026-12-26T05-00-00-{THREAD}.jsonl"


class _Home:
    """One managed home in a workspace on this machine."""

    def __init__(self, root: Path) -> None:
        self.session = uuid.uuid4()
        self.home = home_for(str(self.session))
        self.accessor = LocalAccessor(root / "workspace")
        self.path = self.accessor.path(self.home)

    async def do(self, action: str, *args: str) -> str:
        return await state_action(self.accessor, action, self.home, *args)

    async def restore(self, *, keep_skills: bool = False) -> None:
        await restore_snapshot(
            self.accessor, self.home, snapshot(self.session), keep_skills=keep_skills
        )

    def write(self, name: str, content: str = "x") -> Path:
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    async def open_calls(self, *payloads: dict[str, Any], tail: str = "") -> OpenCalls:
        """Return what the thread's record *payloads* leaves open."""
        lines = [
            json.dumps({"type": _RECORD if "usage" in one else "x", "payload": one})
            for one in payloads
        ]
        self.write(ROLLOUT, "\n".join(lines) + "\n" + tail)
        return await read_open_calls(self.accessor, self.home, THREAD)


@pytest.fixture
def home(tmp_path: Path) -> _Home:
    """Return a workspace whose managed home does not exist yet."""
    return _Home(tmp_path)


def _call(key: str, name: str = "exec_command", **arguments: Any) -> dict[str, Any]:
    return {
        "type": "function_call",
        "call_id": key,
        "name": name,
        "arguments": json.dumps(arguments),
    }


def _output(key: str, output: object = "fine") -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": key, "output": output}


def _ended(key: str) -> dict[str, Any]:
    return {"type": "item_completed", "item": {"id": key}}


async def test_a_marker_exists_from_hold_to_release(home):
    await home.do("hold", "1")
    assert (home.path / "hold-1").exists()
    await home.do("release", "1")
    await home.do("release", "1")
    assert not (home.path / "hold-1").exists()


async def test_a_marker_never_follows_what_the_workspace_put_there(home, tmp_path):
    target = tmp_path / "precious"
    target.write_text("kept")
    (home.write("hold-2")).unlink()
    (home.path / "hold-2").symlink_to(target)
    with pytest.raises(AssertionError, match="FileExistsError"):
        await home.do("hold", "2")
    await home.do("release", "2")
    assert target.read_text() == "kept"
    with pytest.raises(AssertionError, match="AssertionError"):
        await home.do("hold", "../x")


async def test_calls_without_an_output_are_open(home):
    found = await home.open_calls(
        _call("old"),
        {"type": "task_started"},
        _call("done"),
        _call("open"),
        _call("ask", "question"),
        _output("done"),
        tail='{"type": "x", "payload": {"type": "function_call", "call_id": "cu',
    )
    assert found == OpenCalls(
        calls={"open": "exec_command", "ask": "question"},
        scripts=0,
        carried_out=[],
        fits=True,
    )


async def test_responses_without_a_reported_total_are_known(home):
    """Codex adds a response to its total only after the calls it made."""
    used = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    recorded = {"usage": {**used, "cached_input_tokens": 1}}
    counted = {"type": "token_count", "info": {}}
    found = await home.open_calls(recorded, {"type": "task_started"}, recorded, counted)
    assert found.unreported == []
    found = await home.open_calls(recorded, counted, recorded, _call("open"), recorded)
    assert found.unreported == [ResponseUsage(**used)] * 2
    found = await home.open_calls(recorded, {"type": "task_started"}, _call("open"))
    assert found.unreported == [], "of the turn before"


async def test_what_ended_since_the_oldest_running_script_is_known(home):
    going = [{"type": "input_text", "text": "Script running with cell ID 7\nmore"}]
    script = {"type": "custom_tool_call", "call_id": "s", "name": "exec", "input": "x"}
    output = {"type": "custom_tool_call_output", "call_id": "s", "output": going}
    begun = [_ended("before"), script, _ended("nested")]
    found = await home.open_calls(*begun)
    assert (found.calls, found.scripts) == ({"s": "exec"}, 1)
    assert found.carried_out == ["nested"]

    waits = [*begun, output, _ended("later"), _call("w", "wait", cell_id="7")]
    found = await home.open_calls(*waits)
    assert (found.calls, found.scripts) == ({"w": "wait"}, 1)
    assert found.carried_out == ["nested", "later"]

    still = await home.open_calls(*waits, _output("w", going))
    assert (still.calls, still.scripts) == ({}, 1)
    over = await home.open_calls(*waits, _output("w", "Script completed"))
    assert (over.calls, over.scripts, over.carried_out) == ({}, 0, [])


async def test_a_record_that_is_missing_is_no_guess(home):
    home.write(ROLLOUT)
    with pytest.raises(AssertionError, match="AssertionError"):
        await read_open_calls(home.accessor, home.home, str(uuid.uuid4()))


@pytest.mark.parametrize("percent", [91, 101], ids=["near", "beyond"])
async def test_a_state_at_the_limit_does_not_fit(home, percent):
    path = home.write(ROLLOUT, "")
    with path.open("wb") as file:
        file.truncate(MAX_STATE_BYTES * percent // 100)
    found = await read_open_calls(home.accessor, home.home, THREAD)
    assert (found.fits, found.calls) == (False, {})


async def test_a_restore_replaces_the_home_but_maybe_its_skills(home):
    home.write("skills/deploy/SKILL.md", "deploy")
    home.write("stale.txt")
    await home.restore(keep_skills=True)
    assert (home.path / "skills/deploy/SKILL.md").read_text() == "deploy"
    assert not (home.path / "stale.txt").exists()
    await home.restore()
    assert not (home.path / "skills").exists()
    assert [path.name for path in home.path.parent.iterdir()] == ["config"]


@pytest.mark.parametrize("died", ["before", "between", "after"])
async def test_a_restore_goes_on_after_a_worker_that_died_in_it(home, died):
    """The old home is moved away, the new one put there, the old one removed."""
    previous = home.path.parent / "previous"
    skill = home.write("skills/deploy/SKILL.md", "deploy")
    if died != "before":
        home.path.rename(previous)
    if died == "after":
        home.write("sessions/new")
    stage = home.path.parent / ".restore-left"
    stage.mkdir()
    (home.path.parent / ".snapshot-left").write_text("x")
    await home.restore(keep_skills=True)
    assert skill.read_text() == "deploy"
    assert [path.name for path in home.path.parent.iterdir()] == ["config"]


async def test_a_fresh_home_has_nothing_of_the_one_before(home):
    home.write("sessions/old")
    (home.path.parent / "previous/sessions").mkdir(parents=True)
    await home.do("fresh")
    assert list(home.path.iterdir()) == []
    assert [path.name for path in home.path.parent.iterdir()] == ["config"]


async def test_a_corrupt_upload_leaves_the_home_as_it_is(home):
    kept = home.write("sessions/old")
    record = snapshot(home.session)
    payload = json.dumps(record).encode()
    await home.do("prepare")
    part = home.path.parent / "restore-0.part"
    part.write_bytes(payload[:-1] + b"]")
    with pytest.raises(AssertionError, match="AssertionError"):
        await home.do("assemble", "1", hashlib.sha256(payload).hexdigest())
    assert kept.exists()
    record["files"][0]["data"] = base64.b64encode(b"other").decode()
    (home.path.parent / "restore.json").write_text(json.dumps(record))
    with pytest.raises(AssertionError, match="AssertionError"):
        await home.do("restore")
    assert kept.exists()


async def test_chats_that_begin_together_create_their_folders_side_by_side(
    home: _Home,
) -> None:
    accessor, homes = home.accessor, [home_for(str(uuid.uuid4())) for _ in range(12)]
    await asyncio.gather(*(state_action(accessor, "fresh", one) for one in homes))
    assert all(accessor.path(one).is_dir() for one in homes)


async def test_a_home_is_never_reached_through_a_link(home: _Home) -> None:
    elsewhere = home.accessor.root.parent / "elsewhere"
    elsewhere.mkdir()
    (home.accessor.root / ".opencuria").symlink_to(elsewhere)
    with pytest.raises(AssertionError):
        await home.do("fresh")
    assert list(elsewhere.iterdir()) == []
