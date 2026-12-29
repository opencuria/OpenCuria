"""Only the guest boot a start was meant for can tell that it never came."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from src.runtime.managed_process import ProcessGoneError, ProcessState, ProcessStatus
from src.services.process_adoption import attach_if_started

TOKEN = {"boot_id": "boot", "init_starttime": "1"}


def _guest(status: ProcessStatus, **token: str) -> AsyncMock:
    runtime = AsyncMock()
    runtime.attach_process.side_effect = ProcessGoneError(ProcessState(status))
    runtime.probe_managed_token.return_value = {**TOKEN, **token}
    return runtime


async def test_a_process_that_runs_is_attached_to() -> None:
    runtime = AsyncMock()
    handle = await attach_if_started(runtime, "guest", "/control/p", TOKEN)
    assert handle is runtime.attach_process.return_value
    runtime.attach_process.assert_awaited_once_with("guest", "/control/p")
    runtime.probe_managed_token.assert_not_awaited()


async def test_the_same_boot_knows_that_nothing_was_started() -> None:
    runtime = _guest("absent")
    assert await attach_if_started(runtime, "guest", "/control/p", TOKEN) is None


@pytest.mark.parametrize(
    ("runtime", "token", "status"),
    [
        (_guest("absent", boot_id="later"), TOKEN, "gone"),
        (_guest("absent"), None, "gone"),
        (_guest("closed"), TOKEN, "closed"),
        (_guest("lost"), TOKEN, "lost"),
    ],
    ids=["later boot", "unknown boot", "closed", "lost"],
)
async def test_everything_else_is_over(
    runtime: AsyncMock, token: dict[str, str] | None, status: ProcessStatus
) -> None:
    with pytest.raises(ProcessGoneError) as error:
        await attach_if_started(runtime, "guest", "/control/p", token)
    assert error.value.state.status == status


async def test_a_guest_that_does_not_tell_its_boot_is_to_be_asked_again() -> None:
    runtime = _guest("absent")
    runtime.probe_managed_token.side_effect = ConnectionError("away")
    with pytest.raises(ConnectionError):
        await attach_if_started(runtime, "guest", "/control/p", TOKEN)
