"""Git RPC: whitelisted dispatch, dispatch guards and reply correlation."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceStateError,
)
from apps.runners.services.domains.git_operations import GitOperationsService
from apps.runners.services.infra.rpc_registry import PendingGitRequest
from apps.runners.tests.factories import create_runner, create_workspace
from common.exceptions import NotFoundError
from common.workspace_lifecycle import WorkspaceStatus

pytestmark = pytest.mark.django_db(transaction=True)


def _answer(service, workspace, **result):
    """Make the runner transport answer every git request with ``result``."""
    sent: list[dict] = []

    async def emit(runner, event, payload):
        assert event == "git:operation"
        sent.append(payload)
        service.git_operations.handle_git_reply(
            "git:operation_result",
            {
                "request_id": payload["request_id"],
                "workspace_id": str(workspace.id),
                "operation": payload["operation"],
                "ok": True,
                **result,
            },
            runner_id=str(runner.id),
        )

    service.runner_transport.emit_to_runner = AsyncMock(side_effect=emit)
    return sent


async def test_dispatches_whitelisted_payload_and_returns_the_result(
    service, workspace
):
    sent = _answer(service, workspace, repos=[])

    listed = await service.git_operations.run_git_operation(workspace.id, "list_repos")
    staged = await service.git_operations.run_git_operation(
        workspace.id, "stage", repo_path=" /workspace/repo ", args={"paths": ["a.txt"]}
    )

    assert listed["repos"] == []
    assert staged["ok"] is True
    assert sent[0]["workspace_id"] == str(workspace.id)
    assert sent[0]["args"] == {}
    assert "repo_path" not in sent[0]
    assert sent[1]["repo_path"] == "/workspace/repo"
    assert sent[1]["args"] == {"paths": ["a.txt"]}


async def test_runner_failures_are_returned_verbatim(service, workspace):
    _answer(
        service,
        workspace,
        ok=False,
        code="conflict",
        snapshot={"repos": [{"path": "/workspace/repo"}]},
    )

    result = await service.git_operations.run_git_operation(
        workspace.id, "push", repo_path="/workspace/repo", args={}
    )

    assert result["code"] == "conflict"
    assert result["snapshot"] == {"repos": [{"path": "/workspace/repo"}]}


async def test_commit_identity_comes_from_the_account(service, workspace, user):
    user.first_name, user.last_name = "Ada", "Lovelace"
    sent = _answer(service, workspace)

    await service.git_operations.run_git_operation(
        workspace.id,
        "commit",
        repo_path="/workspace/repo",
        args={"message": "hello"},
        user=user,
    )

    assert sent[0]["args"] == {
        "message": "hello",
        "author_name": "Ada Lovelace",
        "author_email": user.email,
    }
    nameless = SimpleNamespace(
        email="bob@example.com", username="", get_full_name=lambda: ""
    )
    anonymous = SimpleNamespace(email="", username="", get_full_name=lambda: "")
    identity = GitOperationsService.commit_identity_for_user
    assert identity(nameless) == ("bob", "bob@example.com")
    assert identity(anonymous) == ("opencuria", "opencuria@localhost")


@pytest.mark.parametrize(
    ("operation", "args"), [("rm_rf_everything", {}), ("commit", {"author_name": "M"})]
)
async def test_invalid_arguments_never_dispatch(service, workspace, operation, args):
    service.runner_transport.emit_to_runner = AsyncMock()

    with pytest.raises(ValueError, match=r"^Unknown (git operation|argument)\b"):
        await service.git_operations.run_git_operation(
            workspace.id, operation, repo_path="/workspace/repo", args=args
        )

    service.runner_transport.emit_to_runner.assert_not_called()


@pytest.mark.parametrize(
    ("state", "error"),
    [
        ("missing", NotFoundError),
        ("offline", RunnerOfflineError),
        ("no_session", RunnerOfflineError),
        ("stopped", WorkspaceStateError),
        ("restarting", WorkspaceStateError),
    ],
)
async def test_dispatch_requires_a_running_idle_workspace_on_a_connected_runner(
    service, sio_mock, runner, workspace, state, error
):
    workspace_id = workspace.id
    if state == "missing":
        workspace_id = uuid.uuid4()
    elif state == "offline":
        runner.status = "offline"
    elif state == "no_session":
        runner.sid = ""
    elif state == "stopped":
        workspace.status = WorkspaceStatus.STOPPED
    else:
        workspace.active_operation = "restarting"
    runner.save()
    workspace.save()

    with pytest.raises(error):
        await service.git_operations.run_git_operation(workspace_id, "list_repos")

    sio_mock.emit.assert_not_awaited()


async def test_timeout_raises_and_cleans_the_pending_request(
    service, workspace, monkeypatch
):
    service.runner_transport.emit_to_runner = AsyncMock()
    monkeypatch.setattr(
        GitOperationsService, "git_timeout_for", classmethod(lambda cls, op: 0.02)
    )

    with pytest.raises(RunnerTimeoutError):
        await service.git_operations.run_git_operation(workspace.id, "list_repos")

    assert service.rpc_registry.git_pending == {}


async def test_transport_errors_propagate(service, workspace):
    service.runner_transport.emit_to_runner = AsyncMock(
        side_effect=RuntimeError("socket down")
    )

    with pytest.raises(RuntimeError, match="socket down"):
        await service.git_operations.run_git_operation(workspace.id, "list_repos")


@pytest.fixture
def pending(service, workspace):
    """A registered list_repos request ``req`` of ``workspace``."""
    loop = asyncio.new_event_loop()
    future = loop.create_future()
    service.rpc_registry.git_pending["req"] = PendingGitRequest(
        future=future, workspace_id=str(workspace.id), operation="list_repos"
    )
    yield future
    service.rpc_registry.git_pending.pop("req", None)
    loop.close()


def _reply(service, workspace, runner_id, **changes):
    data = {
        "request_id": "req",
        "workspace_id": str(workspace.id),
        "operation": "list_repos",
        "ok": True,
        **changes,
    }
    service.git_operations.handle_git_reply(
        "git:operation_result",
        {key: value for key, value in data.items() if value is not None},
        runner_id=runner_id,
    )


@pytest.mark.parametrize("internal", [False, True])
def test_exact_reply_resolves_the_waiter(service, runner, workspace, pending, internal):
    _reply(service, workspace, None if internal else str(runner.id))

    assert pending.result()["ok"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"workspace_id": None},
        {"workspace_id": "not-a-uuid"},
        {"workspace_id": "other"},
        {"operation": None},
        {"operation": "push"},
        {"operation": {"name": "list_repos"}},
        {"runner": "foreign"},
        {"runner": "internal", "workspace_id": "other"},
    ],
)
def test_mismatched_replies_never_resolve_the_waiter(
    service, runner, workspace, user, pending, change
):
    """A foreign or mismatched reply keeps the waiter for the exact answer."""
    change = dict(change)
    sender = change.pop("runner", "owner")
    if change.get("workspace_id") == "other":
        change["workspace_id"] = str(
            create_workspace(runner=runner, created_by=user).id
        )
    runner_id = {
        "owner": str(runner.id),
        "internal": None,
        "foreign": str(create_runner(runner.organization).id),
    }[sender]

    _reply(service, workspace, runner_id, **change)

    assert not pending.done()
    _reply(service, workspace, str(runner.id))
    assert pending.done()
