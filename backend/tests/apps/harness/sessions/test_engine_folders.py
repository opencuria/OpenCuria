"""The folders that Claude Code and Codex keep in a workspace go with their chats."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from structlog.testing import capture_logs

from apps.harness.access.base import RunnerAccessorError
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.engine_folders import EngineFolders
from tests.apps.harness.support.helpers import make_service, poll_until
from tests.apps.harness.support.local_guest import LocalGuest
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def guest(tmp_path: Path) -> LocalGuest:
    """Return a workspace on this machine."""
    return LocalGuest(tmp_path / "workspace")


def _chat(workspace: Any, engine: str) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=workspace,
        organization_id=workspace.organization_id,
        harness_id=engine,
    )


def _folder(guest: LocalGuest, engine: str, chat: uuid.UUID) -> Path:
    folder = guest.path(f"/workspace/.opencuria/harness/{engine}/{chat}")
    (folder / "config").mkdir(parents=True)
    return folder


async def _swept(accessor_factory: Any, workspace: Any) -> None:
    started: list[Any] = []
    folders = EngineFolders(HarnessSessionRepository, accessor_factory, started.append)
    folders.sweep(workspace.id)
    for sweep in started:
        await sweep


async def _delete(guest: LocalGuest, chat: HarnessSession) -> None:
    """Delete the chat and wait for what the service does behind the answer."""
    service, _, _ = make_service(accessor=guest)
    await service.delete_session(chat.id)
    await poll_until(lambda: not service.background.busy)


@pytest.mark.parametrize("engine", ["claude", "codex"])
async def test_a_deleted_chat_takes_its_folder_along(
    harness_workspace, guest, engine
) -> None:
    gone, kept = [
        await sync_to_async(_chat)(harness_workspace, engine) for _ in range(2)
    ]
    folders = [_folder(guest, engine, chat.id) for chat in (gone, kept)]
    await _delete(guest, gone)
    assert [folder.exists() for folder in folders] == [False, True]


async def test_a_deleted_native_chat_leaves_the_workspace_alone(
    harness_workspace, guest
) -> None:
    chat = await sync_to_async(_chat)(harness_workspace, "native")
    orphan = _folder(guest, "claude", uuid.uuid4())
    await _delete(guest, chat)
    assert orphan.exists()


async def test_only_the_chats_of_this_workspace_keep_a_folder(
    harness_workspace, guest
) -> None:
    """A workspace made from another one brings the folders of its chats along."""
    elsewhere = await sync_to_async(create_workspace)(
        runner=harness_workspace.runner,
        name="Other workspace",
        created_by=harness_workspace.created_by,
    )
    kept, copied = [
        _folder(guest, "codex", (await sync_to_async(_chat)(workspace, "codex")).id)
        for workspace in (harness_workspace, elsewhere)
    ]

    async def opened(_workspace: str) -> LocalGuest:
        return guest

    with capture_logs() as logs:
        await _swept(opened, harness_workspace)
    assert (kept.exists(), copied.exists()) == (True, False)
    [removed] = [log for log in logs if log["event"] == "engine_folders_removed"]
    assert removed["count"] == 1


async def test_a_workspace_that_does_not_answer_is_swept_later(
    harness_workspace,
) -> None:
    def stopped(_workspace: str) -> LocalGuest:
        raise RunnerAccessorError("the workspace is not running")

    with capture_logs() as logs:
        await _swept(stopped, harness_workspace)
    assert [log["event"] for log in logs] == ["engine_folders_not_swept"]


async def test_nothing_is_swept_without_access_to_workspaces(harness_workspace) -> None:
    await _swept(None, harness_workspace)
