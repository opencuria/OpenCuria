"""Live runtime calls are admitted by the capture fence of their workspace."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field

import pytest

from src.runtime.fencing import InteractionFence, live_interaction

WORKSPACE = uuid.UUID(int=41)


class RecordingFence:
    """A fence that records the workspaces it admitted and when."""

    def __init__(self, log: list[str]) -> None:
        self.log = log

    def interaction(
        self, workspace_id: uuid.UUID, *, coordinated: bool = False
    ) -> AbstractAsyncContextManager[None]:
        @asynccontextmanager
        async def admitted() -> AsyncGenerator[None, None]:
            self.log.append(f"enter {workspace_id} coordinated={coordinated}")
            try:
                yield
            finally:
                self.log.append(f"exit {workspace_id}")

        return admitted()

    def check_current(self, workspace_id: uuid.UUID) -> None:
        self.log.append(f"check {workspace_id}")


@dataclass
class _Entry:
    workspace_id: uuid.UUID


@dataclass
class Component:
    """A runtime component with terminal and stream registries."""

    log: list[str] = field(default_factory=list)
    fenced: bool = True
    _terminals: dict[str, _Entry] = field(default_factory=dict)
    _streams: dict[str, object] = field(default_factory=dict)

    @property
    def capture_fence(self) -> InteractionFence | None:
        return RecordingFence(self.log) if self.fenced else None

    @live_interaction
    async def exec(self, workspace_id: uuid.UUID, command: str = "true") -> str:
        self.log.append(f"run {command}")
        return f"ran {command}"

    @live_interaction
    async def write(self, terminal_id: str, data: bytes) -> int:
        self.log.append("write")
        return len(data)

    @live_interaction
    async def send(self, connection_id: str) -> None:
        self.log.append("send")

    @live_interaction
    async def fail(self, workspace_id: uuid.UUID) -> None:
        self.log.append("fail")
        raise OSError("guest gone")

    @live_interaction
    async def status(self, instance_id: str) -> str:
        self.log.append("status")
        return instance_id


@pytest.mark.parametrize("by_keyword", [False, True])
async def test_calls_naming_a_workspace_run_inside_its_fence(by_keyword):
    component = Component()
    if by_keyword:
        result = await component.exec(command="ls", workspace_id=WORKSPACE)
    else:
        result = await component.exec(WORKSPACE, "ls")

    assert result == "ran ls"
    assert component.log == [
        f"enter {WORKSPACE} coordinated=False",
        "run ls",
        f"exit {WORKSPACE}",
    ]


async def test_terminal_calls_are_fenced_by_their_terminals_workspace():
    component = Component(_terminals={"t1": _Entry(WORKSPACE)})

    assert await component.write("t1", b"abc") == 3
    assert component.log == [
        f"enter {WORKSPACE} coordinated=False",
        "write",
        f"exit {WORKSPACE}",
    ]


async def test_stream_calls_are_fenced_by_their_streams_workspace():
    component = Component(_streams={"c1": _Entry(WORKSPACE)})

    await component.send("c1")

    assert component.log[0] == f"enter {WORKSPACE} coordinated=False"


@pytest.mark.parametrize(
    ("component", "call"),
    [
        (Component(), "unknown terminal"),
        (Component(_streams={"c1": object()}), "stream without a workspace"),
        (Component(fenced=False), "no fence"),
    ],
)
async def test_calls_without_a_workspace_or_fence_run_unfenced(component, call):
    if call == "no fence":
        await component.exec(WORKSPACE, "ls")
        assert component.log == ["run ls"]
    elif call == "unknown terminal":
        await component.write("missing", b"")
        assert component.log == ["write"]
    else:
        await component.send("c1")
        assert component.log == ["send"]


async def test_calls_that_name_no_target_run_unfenced():
    component = Component()

    assert await component.status("instance") == "instance"
    assert component.log == ["status"]


async def test_failures_leave_the_fence_before_they_propagate():
    component = Component()

    with pytest.raises(OSError, match="guest gone"):
        await component.fail(WORKSPACE)
    assert component.log[-1] == f"exit {WORKSPACE}"


def test_the_guard_keeps_the_methods_identity():
    assert Component.exec.__name__ == "exec"
    assert Component.write.__qualname__ == "Component.write"
