"""Tests for a run's own task and the task that names its chat."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from apps.harness.runs.launch import RunLaunch, RunLaunchPorts
from apps.harness.runs.state import RunRegistry
from tests.apps.harness.support.helpers import poll_until

TURN = str(uuid.UUID(int=1))
HOLDER = "title:1"


class World:
    """A launch whose title model answers when it is told to."""

    def __init__(self) -> None:
        self.answer = asyncio.Event()
        self.titles: list[str] = []
        self.released: list[tuple[str, str]] = []
        self.release_error: Exception | None = None
        self.release = asyncio.Event()
        self.release.set()
        self.followed: list[tuple[asyncio.Task[object], str]] = []
        self.finalized: list[object] = []
        self.done: list[str] = []
        self.registry = RunRegistry()
        self.executed = asyncio.Event()
        self.prompt: SimpleNamespace | None = SimpleNamespace(content="stored prompt")
        self.context: dict[str, Any] = {
            "session_id": str(uuid.uuid4()),
            "organization_id": str(uuid.uuid4()),
            "provider_turn_id": TURN,
            "user_message_id": str(uuid.uuid4()),
            "title": None,
        }
        self.launch = RunLaunch(
            RunLaunchPorts(
                execute_run=self._execute,
                finalize_unstarted_run=self._finalize,
                finish_provider_hold=self._finish_hold,
                on_run_task_done=lambda _task, key: self.done.append(key),
                run_registry=self.registry,
                spawn_background=asyncio.ensure_future,
                watch_provider_followup=lambda _context, task, holder: (
                    self.followed.append((task, holder))
                ),
                messages=self._messages(),
                metadata=Mock(generate_title=AsyncMock(side_effect=self._name)),
            )
        )

    def _messages(self) -> Any:
        return Mock(get_by_id=lambda _id: self.prompt)

    async def _name(self, *, prompt: str, **_authority: object) -> None:
        await self.answer.wait()
        self.titles.append(prompt)

    async def _finish_hold(self, turn_id: str, holder: str) -> None:
        await self.release.wait()
        if self.release_error is not None:
            raise self.release_error
        self.released.append((turn_id, holder))

    async def _execute(self, **_turn: object) -> None:
        self.registry.ensure(self.key).execution_started = True
        self.executed.set()

    async def _finalize(self, _session: object, assistant: object) -> None:
        self.finalized.append(assistant)

    @property
    def key(self) -> str:
        return self.context["session_id"]

    @property
    def turn(self) -> Any:
        session = SimpleNamespace(id=uuid.UUID(self.key), parent_id=None)
        return {"session": session, "assistant": "answer"}


@pytest.fixture
async def world() -> World:
    return World()


async def test_a_title_releases_its_hold_once_it_is_stored(world):
    world.launch.spawn_title(world.context, "prompt", HOLDER)
    await asyncio.sleep(0)
    assert world.released == []
    world.answer.set()
    await poll_until(lambda: world.context["title"] is None)
    assert world.titles == ["prompt"]
    assert world.released == [(TURN, HOLDER)]
    assert [holder for _task, holder in world.followed] == [HOLDER]
    # Nothing is due any more, so nothing travels with the run.
    assert world.launch.stop_title(world.context) == ""


async def test_a_stopped_title_leaves_its_hold_to_whoever_names_the_chat(world):
    world.launch.spawn_title(world.context, "prompt", HOLDER)
    await asyncio.sleep(0)
    task, _holder = world.context["title"]
    assert world.launch.stop_title(world.context) == HOLDER
    await asyncio.wait({task})
    await asyncio.sleep(0)
    assert task.cancelled()
    assert world.titles == world.released == []

    world.answer.set()
    world.launch.resume_title(world.context, HOLDER)
    await poll_until(lambda: world.released)
    assert world.titles == ["stored prompt"]
    assert world.released == [(TURN, HOLDER)]


async def test_a_hold_that_is_not_released_yet_travels_with_the_run(world):
    """The title is stored; the next worker releases the hold it may still have."""
    world.answer.set()
    world.release.clear()
    world.launch.spawn_title(world.context, "prompt", HOLDER)
    await poll_until(lambda: world.titles)
    assert world.launch.stop_title(world.context) == HOLDER
    assert world.context["title"] is None


async def test_a_hold_whose_release_failed_travels_with_the_run(world):
    world.answer.set()
    world.release_error = RuntimeError("database unavailable")
    world.launch.spawn_title(world.context, "prompt", HOLDER)
    title, _holder = world.context["title"]
    await poll_until(lambda: world.context["title"][0] is not title)
    release, _holder = world.context["title"]
    await asyncio.wait({release})
    await asyncio.sleep(0)
    assert isinstance(release.exception(), RuntimeError)
    assert world.launch.stop_title(world.context) == HOLDER


async def test_a_prompt_that_is_gone_names_no_chat(world):
    world.prompt = None
    world.launch.resume_title(world.context, HOLDER)
    await poll_until(lambda: world.released)
    assert world.titles == []


async def test_a_turn_belongs_to_its_task(world):
    task = world.launch.execute(world.turn)
    assert world.registry.get_task(world.key) is task
    await asyncio.wait_for(world.executed.wait(), 1)
    await poll_until(lambda: world.done == [world.key])
    assert world.finalized == []


async def test_a_turn_stopped_before_its_first_step_is_still_finalized(world):
    task = world.launch.execute(world.turn)
    task.cancel()
    await poll_until(lambda: len(world.done) == 2)
    assert not world.executed.is_set()
    assert world.finalized == ["answer"]
