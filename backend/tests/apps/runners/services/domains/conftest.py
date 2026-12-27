"""A runner with terminals, an API process and those who may use them."""

from __future__ import annotations

import pytest

from apps.accounts.models import User
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.services.domains import terminal_sessions
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member
from tests.apps.runners.support.terminals import (
    CAPABILITIES,
    ApiProcess,
    TerminalRunner,
    connect_runner,
)


@pytest.fixture
def machine(runner: Runner) -> TerminalRunner:
    """The runner's side of its terminals."""
    return TerminalRunner(runner)


@pytest.fixture
def owner(workspace: Workspace, user: User) -> User:
    """The owner of the workspace, a member of its organization."""
    return create_member(workspace.organization, user)


@pytest.fixture
def member(workspace: Workspace) -> User:
    """Another member who may use the shared workspace."""
    Workspace.objects.filter(pk=workspace.pk).update(sharing=WorkspaceSharing.USE)
    return create_member(workspace.organization)


@pytest.fixture
async def api(
    monkeypatch: pytest.MonkeyPatch,
    machine: TerminalRunner,
    runner: Runner,
    owner: User,
) -> ApiProcess:
    """An API process with a connected runner; nothing waits long."""
    monkeypatch.setattr(terminal_sessions, "RUNNER_WAIT_SECONDS", 0.6)
    monkeypatch.setattr(terminal_sessions, "_LOOK_SECONDS", 0.01)
    await connect_runner(runner, *CAPABILITIES)
    return ApiProcess(monkeypatch, machine)
