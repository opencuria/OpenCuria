"""Removals end with exactly one outcome; what is gone already counts as removed."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from src.operations.commands import CommandResult, LifecycleCommands

WORKSPACE = uuid.UUID(int=1)
IMAGE = {"task_id": "task", "image_instance_id": "image", "image_ref": "/image.qcow2"}


class _Registry:
    """What the runtime lists, as of the last scan."""

    def __init__(self, listed: set[uuid.UUID], known: set[uuid.UUID]) -> None:
        self.listed, self._known = listed, known

    def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id in self._known

    async def sync_from_runtime(self) -> None:
        self._known = set(self.listed)


async def _remove(registry: _Registry, *, works: bool = True) -> CommandResult:
    async def remove(workspace_id: uuid.UUID) -> None:
        if works:
            registry.listed.discard(workspace_id)

    service = SimpleNamespace(
        registry=registry, lifecycle=SimpleNamespace(remove_workspace=remove)
    )
    commands = LifecycleCommands(cast(Any, service), cast(Any, None), AsyncMock())
    return await commands.on_remove_workspace(
        {"task_id": "task", "workspace_id": str(WORKSPACE)}
    )


@pytest.mark.parametrize(
    ("listed", "known", "outcome"),
    [
        ({WORKSPACE}, {WORKSPACE}, "deleted"),
        ({WORKSPACE}, set[uuid.UUID](), "deleted"),
        (set[uuid.UUID](), set[uuid.UUID](), "already_absent"),
    ],
    ids=["known", "found by a scan", "gone already"],
)
async def test_a_removed_workspace_tells_whether_there_was_one(
    listed: set[uuid.UUID], known: set[uuid.UUID], outcome: str
) -> None:
    result = await _remove(_Registry(set(listed), set(known)))
    assert (result.event, result.data) == (
        "workspace:removed",
        {
            "task_id": "task",
            "workspace_id": str(WORKSPACE),
            "result": outcome,
            "already_absent": outcome == "already_absent",
        },
    )


async def test_a_workspace_that_is_still_listed_was_not_removed() -> None:
    result = await _remove(_Registry({WORKSPACE}, {WORKSPACE}), works=False)
    assert result.event == "workspace:error"
    assert result.data["outcome_known"] is False


@pytest.mark.parametrize("outcome", ["deleted", "already_absent"])
async def test_a_deleted_image_tells_whether_there_was_one(outcome: str) -> None:
    delete = AsyncMock(return_value=outcome)
    result = await _delete_image(delete)
    delete.assert_awaited_once_with(image_ref="/image.qcow2")
    assert (result.event, result.data) == (
        "image_instance:deleted",
        {**IMAGE, "result": outcome, "already_absent": outcome == "already_absent"},
    )


async def test_an_image_that_cannot_be_deleted_is_reported() -> None:
    result = await _delete_image(AsyncMock(side_effect=OSError("busy")))
    assert (result.event, result.data["task_id"]) == (
        "image_instance:delete_failed",
        "task",
    )


async def _delete_image(delete: AsyncMock) -> CommandResult:
    service = SimpleNamespace(images=SimpleNamespace(delete_image_reference=delete))
    commands = LifecycleCommands(cast(Any, service), cast(Any, None), AsyncMock())
    return await commands.on_delete_image_instance(dict(IMAGE))
