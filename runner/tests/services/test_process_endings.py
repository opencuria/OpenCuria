"""Guest processes nobody needs any more are ended until that is proven."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import pytest

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeStatus
from src.services import process_endings
from src.services.process_endings import ProcessEndings, end_process
from src.services.workspace_targets import WorkspaceTargets

WORKSPACE = uuid.UUID(int=1)


def _guest(status: str = "running") -> AsyncMock:
    runtime = AsyncMock()
    runtime.get_workspace_status.return_value = RuntimeStatus("instance", status)
    return runtime


async def _end(runtime: AsyncMock) -> None:
    info = WorkspaceInfo(WORKSPACE, "instance", "running")
    targets = WorkspaceTargets(lambda _: info, lambda _: runtime)
    await end_process(targets, WORKSPACE, "instance", "/control/p")


async def test_an_unreachable_guest_is_asked_until_the_end_is_proven() -> None:
    runtime = _guest()
    runtime.close_managed_process.side_effect = [ConnectionError, False, True]
    await _end(runtime)
    assert runtime.close_managed_process.await_count == 3
    runtime.close_managed_process.assert_awaited_with("instance", "/control/p")


@pytest.mark.parametrize("status", ["stopped", "removed", "failed"])
async def test_a_guest_that_is_off_runs_nothing(status: str) -> None:
    runtime = _guest(status)
    runtime.close_managed_process.side_effect = ConnectionError
    await _end(runtime)
    runtime.close_managed_process.assert_awaited_once()


async def test_a_removed_workspace_took_its_processes_along() -> None:
    def gone(_workspace_id: uuid.UUID) -> AsyncMock:
        raise ValueError("unknown workspace")

    targets = WorkspaceTargets(AsyncMock(), gone)
    await end_process(targets, WORKSPACE, "instance", "/control/p")


async def test_a_guest_that_stays_away_is_asked_ever_more_rarely() -> None:
    """However long that takes: nobody else ends the process."""
    runtime = _guest()
    runtime.close_managed_process.side_effect = [ConnectionError] * 60 + [True]
    runtime.get_workspace_status.side_effect = RuntimeError("libvirt is away")
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    with patch.object(process_endings.asyncio, "sleep", sleep):
        await _end(runtime)
    assert pauses[:4] == [0.5, 1, 2, 4]
    assert pauses[-1] == max(pauses) == 60
    assert sum(pauses) > 3000


async def test_a_runner_that_leaves_ends_nothing_any_more() -> None:
    """The next process has adopted the processes by then."""
    endings = ProcessEndings()
    under_way = AsyncMock(side_effect=asyncio.Event().wait)
    later = AsyncMock()
    first = endings.start(under_way)
    await asyncio.sleep(0)

    await endings.stop()
    await endings.start(later)

    assert first.cancelled()
    under_way.assert_awaited_once()
    later.assert_not_called()
