"""The program that works in the home of a Codex thread in the workspace."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from apps.harness.engines.codex.home import (
    OpenCalls,
    ResponseUsage,
    home_action,
    read_open_calls,
)
from tests.apps.harness.support.local_guest import LocalGuest

THREAD = str(uuid.uuid4())
#: A line that names its kind outside its payload.
_RECORD = "token_usage_record"
ROLLOUT = f"sessions/2026/12/26/rollout-2026-12-26T05-00-00-{THREAD}.jsonl"


def _new_home() -> str:
    return f"/workspace/.opencuria/harness/codex/{uuid.uuid4()}/config"


class _Home:
    """One home in a workspace on this machine."""

    def __init__(self, root: Path) -> None:
        self.home = _new_home()
        self.accessor = LocalGuest(root / "workspace")
        self.path = self.accessor.path(self.home)

    async def do(self, action: str, *args: str) -> str:
        return await home_action(self.accessor, action, self.home, *args)

    async def configure(self, content: str) -> None:
        await self.do("config", base64.b64encode(content.encode()).decode())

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
    """Return a workspace whose home does not exist yet."""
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
    with pytest.raises(RuntimeError, match="hold"):
        await home.do("hold", "2")
    await home.do("release", "2")
    assert target.read_text() == "kept"
    with pytest.raises(RuntimeError, match="hold"):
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
    with pytest.raises(RuntimeError, match="calls"):
        await read_open_calls(home.accessor, home.home, str(uuid.uuid4()))


async def test_a_turn_renews_the_configuration_and_keeps_the_rest(home):
    """The holds were for the hooks of a process that has ended."""
    rollout = home.write(ROLLOUT)
    await home.configure("old = 1")
    await home.do("hold", "7")
    await home.configure("new = 1")
    assert (home.path / "config.toml").read_text() == "new = 1"
    assert not list(home.path.glob("hold-*"))
    assert rollout.exists()


async def test_the_configuration_never_follows_what_the_workspace_put_there(
    home, tmp_path
):
    target = tmp_path / "precious"
    target.write_text("kept")
    home.write("config.toml").unlink()
    (home.path / "config.toml").symlink_to(target)
    await home.configure("new = 1")
    assert target.read_text() == "kept"
    assert not (home.path / "config.toml").is_symlink()


async def test_chats_that_begin_together_create_their_folders_side_by_side(
    home: _Home,
) -> None:
    accessor, homes = home.accessor, [_new_home() for _ in range(12)]
    await asyncio.gather(*(home_action(accessor, "hold", one, "1") for one in homes))
    assert all(accessor.path(one).is_dir() for one in homes)


async def test_a_home_is_never_reached_through_a_link(home: _Home) -> None:
    elsewhere = home.accessor.root.parent / "elsewhere"
    elsewhere.mkdir()
    (home.accessor.root / ".opencuria").symlink_to(elsewhere)
    with pytest.raises(RuntimeError, match="hold"):
        await home.do("hold", "1")
    assert list(elsewhere.iterdir()) == []
