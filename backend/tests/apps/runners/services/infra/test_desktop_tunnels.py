"""Desktop WebSocket tunnels: frames only from the owning runner, closes on loss."""

from __future__ import annotations

import base64

import pytest

from apps.runners.services.infra import desktop_tunnels
from apps.runners.services.infra.desktop_tunnels import (
    close_runner_ws_tunnels,
    push_runner_ws_closed,
    push_runner_ws_frame,
    register_ws_tunnel,
    unregister_ws_tunnel,
)


@pytest.fixture(autouse=True)
def _isolated_tunnels(monkeypatch):
    monkeypatch.setattr(desktop_tunnels, "_WS_TUNNELS", {})


def _drain(queue) -> list[object]:
    frames = []
    while not queue.empty():
        frames.append(queue.get_nowait())
    return frames


async def test_text_and_binary_frames_reach_the_viewer_in_order():
    queue = register_ws_tunnel("t", "w", "r", runner_sid="sid")
    await push_runner_ws_frame("t", "r", text="RFB 003.008")
    await push_runner_ws_frame(
        "t", "r", data=base64.b64encode(b"\x00\x01").decode(), encoding="base64"
    )
    await push_runner_ws_frame("t", "r", data="raw")
    await push_runner_ws_frame("t", "r")
    assert _drain(queue) == [
        {"type": "text", "data": "RFB 003.008"},
        {"type": "binary", "data": b"\x00\x01"},
        {"type": "binary", "data": b"raw"},
    ]


async def test_frames_of_other_runners_or_unknown_tunnels_are_dropped():
    queue = register_ws_tunnel("t", "w", "r")
    await push_runner_ws_frame("t", "intruder", text="x")
    await push_runner_ws_closed("t", "intruder", code=1000)
    await push_runner_ws_frame("unknown", "r", text="x")
    await push_runner_ws_closed("unknown", "r")
    assert queue.empty()


async def test_the_runner_close_code_is_relayed():
    queue = register_ws_tunnel("t", "w", "r")
    await push_runner_ws_closed("t", "r")
    await push_runner_ws_closed("t", "r", code=4001)
    assert _drain(queue) == [
        {"type": "close", "code": 1000},
        {"type": "close", "code": 4001},
    ]


async def test_a_lost_runner_session_fails_only_its_viewers():
    lost = register_ws_tunnel("a", "w1", "r", runner_sid="old")
    also_lost = register_ws_tunnel("b", "w2", "r", runner_sid="old")
    other = register_ws_tunnel("c", "w3", "r", runner_sid="new")
    await close_runner_ws_tunnels("old")
    assert _drain(lost) == _drain(also_lost) == [{"type": "close", "code": 1011}]
    assert other.empty()


async def test_unregistered_tunnels_take_no_more_frames():
    queue = register_ws_tunnel("t", "w", "r", runner_sid="sid")
    unregister_ws_tunnel("t")
    unregister_ws_tunnel("t")
    await push_runner_ws_frame("t", "r", text="late")
    await close_runner_ws_tunnels("sid")
    assert queue.empty()
