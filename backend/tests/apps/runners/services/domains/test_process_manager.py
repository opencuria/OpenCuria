"""Background processes: start/restart/stop RPCs, reconciliation and replies."""

from __future__ import annotations

import asyncio
import copy
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from django.db import IntegrityError
from django.utils import timezone

from apps.runners.enums import ProcessStatus, TaskType
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, WorkspaceProcess
from apps.runners.repositories.processes import NewProcess
from apps.runners.services.domains.process_manager import ProcessLaunch
from apps.runners.services.domains.process_rpc import ProcessRpc
from apps.runners.services.infra.rpc_registry import (
    PendingProcessRequest,
    RpcRegistryService,
)
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_runner as runner_events
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_runner, create_workspace

pytestmark = pytest.mark.django_db(transaction=True)
NOT_FOUND = {"stopped": False, "error": "Background process abc not found"}


def _running(service, workspace, pid: int | None = 4242) -> WorkspaceProcess:
    process = service.processes.create(
        NewProcess(
            process_id=uuid.uuid4(),
            workspace=workspace,
            command="sleep 60",
            workdir="/workspace",
            name=f"sleeper-{uuid.uuid4().hex[:6]}",
        )
    )
    if pid is not None:
        service.processes.update_status(process.id, status="running", pid=pid)
        process.refresh_from_db()
    return process


def _definition(workspace, name: str = "configured") -> WorkspaceProcess:
    """A never-started persistent definition, as restored from an image."""
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name=name,
        command="python -m app",
        workdir="/app",
        status=ProcessStatus.EXITED,
        run_count=0,
    )


def _runner_answers(service, workspace, sender=None, **answers):
    """Answer process RPCs per event name; a list answers successive calls."""
    sent: list[str] = []

    async def emit(runner, event, payload):
        name = event.removeprefix("harness:")
        sent.append(name)
        answer = answers.get(name)
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(payload)
        if answer is None:
            return
        assert isinstance(answer, dict)
        service.process_rpc.handle_reply(
            f"{event}_result",
            {
                "request_id": payload["request_id"],
                "workspace_id": str(workspace.id),
                **answer,
            },
            runner_id=str((sender or runner).id),
        )

    service.runner_transport.emit_to_runner = AsyncMock(side_effect=emit)
    return sent


@pytest.fixture
def pushes(service) -> list[tuple[object, ...]]:
    pushes: list[tuple[object, ...]] = []
    service.frontend_bus.forward_to_frontend = lambda *args: pushes.append(args)
    return pushes


async def test_start_persists_the_runner_pid_and_announces_it(
    service, workspace, user, pushes
):
    _runner_answers(
        service,
        workspace,
        process_start=lambda payload: {
            "process_id": payload["process_id"],
            "pid": 4242,
            "log_path": ".opencuria/processes/abc.log",
            "status": "running",
        },
    )

    process = await service.process_manager.start_process(
        workspace.id,
        ProcessLaunch(command="sleep 60", name="s", workdir="/workspace", env={}),
        user=user,
    )

    assert (process.pid, process.status) == (4242, ProcessStatus.RUNNING)
    assert process.log_path == ".opencuria/processes/abc.log"
    assert WorkspaceProcess.objects.filter(id=process.id).exists()
    assert pushes[0][0] == "process:status_changed"


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_never_started_definitions_keep_their_row_and_first_log(
    service, workspace, user, pushes, action
):
    definition = _definition(workspace)
    rpc = AsyncMock(return_value={"pid": 2121})
    service.process_rpc.call = rpc

    if action == "start":
        started = await service.process_manager.start_process(
            workspace.id,
            ProcessLaunch(command="python -m new", name="configured", workdir="/srv"),
            user=user,
        )
    else:
        started = await service.process_manager.restart_process(
            workspace.id, definition.id, user=user
        )

    command, workdir = (
        ("python -m new", "/srv") if action == "start" else ("python -m app", "/app")
    )
    assert (started.id, started.run_count) == (definition.id, 1)
    assert (started.command, started.workdir) == (command, workdir)
    payload = _sent_payload(rpc)
    assert payload["process_id"] == str(definition.id)
    assert (payload["command"], payload["workdir"], payload["env"]) == (
        command,
        workdir,
        {},
    )
    assert payload["run_count"] == 1
    assert payload["log_path"] == (
        f"/workspace/.opencuria/processes/{definition.id}_r1.log"
    )


async def test_a_concurrent_create_restarts_the_winner_at_run_one(
    service, workspace, user, pushes
):
    winner = _definition(workspace, name="race-winner")
    rpc = AsyncMock(return_value={"pid": 3232})
    service.process_rpc.call = rpc

    with (
        patch.object(service.processes, "get_by_name", side_effect=[None, winner]),
        patch.object(service.processes, "create", side_effect=IntegrityError),
    ):
        started = await service.process_manager.start_process(
            workspace.id,
            ProcessLaunch(command="python -m winner", name="race-winner"),
            user=user,
        )

    assert (started.id, started.run_count) == (winner.id, 1)
    assert _sent_payload(rpc)["run_count"] == 1


async def test_only_one_of_two_stale_restarts_wins(service, workspace, user, pushes):
    definition = _definition(workspace)
    both_resolved = asyncio.Event()
    resolved: list[WorkspaceProcess] = []

    async def stale_copy(*args, **kwargs):
        resolved.append(copy.copy(definition))
        if len(resolved) == 2:
            both_resolved.set()
        await both_resolved.wait()
        return resolved[-1]

    service.process_manager._resolve_process = AsyncMock(side_effect=stale_copy)
    rpc = AsyncMock(return_value={"pid": 4343})
    service.process_rpc.call = rpc

    outcomes = await asyncio.gather(
        service.process_manager.restart_process(workspace.id, definition.id, user=user),
        service.process_manager.restart_process(workspace.id, definition.id, user=user),
        return_exceptions=True,
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "ConflictError",
        "WorkspaceProcess",
    ]
    rpc.assert_awaited_once()
    definition.refresh_from_db()
    assert (definition.status, definition.run_count) == (ProcessStatus.RUNNING, 1)


async def test_runner_start_error_marks_the_row_failed(service, workspace, user):
    _runner_answers(
        service,
        workspace,
        process_start=lambda payload: {
            "process_id": payload["process_id"],
            "error": "boom",
        },
    )

    with pytest.raises(ConflictError):
        await service.process_manager.start_process(
            workspace.id, ProcessLaunch(command="sleep 60", name="sleeper"), user=user
        )

    failed = WorkspaceProcess.objects.get()
    assert (failed.status, failed.run_count) == (ProcessStatus.FAILED, 1)


async def test_start_ignores_replies_of_a_foreign_runner(service, workspace, user):
    foreign = create_runner(workspace.runner.organization)
    _runner_answers(
        service,
        workspace,
        sender=foreign,
        process_start=lambda payload: {"process_id": payload["process_id"], "pid": 1},
    )
    service.process_rpc.RPC_TIMEOUT_SECONDS = 0.05

    with pytest.raises(ConflictError):
        await service.process_manager.start_process(
            workspace.id, ProcessLaunch(command="sleep 60", name="sleeper"), user=user
        )


@pytest.mark.parametrize(
    ("state", "error"),
    [
        ("offline", RunnerOfflineError),
        ("stopped", WorkspaceStateError),
        ("missing", NotFoundError),
    ],
)
async def test_start_requires_a_running_workspace_on_an_online_runner(
    service, offline_runner, workspace, user, state, error
):
    workspace_id = uuid.uuid4() if state == "missing" else workspace.id
    if state == "offline":
        workspace_id = create_workspace(
            runner=offline_runner, status=WorkspaceStatus.RUNNING, created_by=user
        ).id
    elif state == "stopped":
        workspace.status = WorkspaceStatus.STOPPED
        workspace.save()

    with pytest.raises(error):
        await service.process_manager.start_process(
            workspace_id, ProcessLaunch(command="sleep 60", name="sleeper"), user=user
        )


async def test_stop_kills_the_process_and_finished_rows_are_left_alone(
    service, workspace, pushes
):
    process = _running(service, workspace)
    sent = _runner_answers(
        service,
        workspace,
        process_stop={
            "process_id": str(process.id),
            "stopped": True,
            "status": "killed",
        },
    )

    stopped = await service.process_manager.stop_process(workspace.id, process.id)

    assert stopped.status == ProcessStatus.KILLED
    assert pushes[0][0] == "process:status_changed"
    again = await service.process_manager.stop_process(workspace.id, process.id)
    assert again.status == ProcessStatus.KILLED
    assert sent == ["process_stop"]


@pytest.mark.parametrize(
    ("verified", "expected", "stops"),
    [
        ({"status": "running", "pid": 4242}, ProcessStatus.KILLED, 2),
        ({"status": "exited", "exit_code": 3}, ProcessStatus.EXITED, 1),
        (None, ProcessStatus.RUNNING, 1),
    ],
    ids=["reattached", "exited", "verify-timeout"],
)
async def test_stop_of_a_process_the_runner_does_not_know_verifies_first(
    service, workspace, pushes, verified, expected, stops
):
    """Live processes are stopped again; a failed verify fails open."""
    process = _running(service, workspace)
    stopped = {"process_id": str(process.id), "stopped": True, "status": "killed"}
    sent = _runner_answers(
        service,
        workspace,
        process_stop=[NOT_FOUND, stopped],
        process_verify=(
            None
            if verified is None
            else {"processes": [{"process_id": str(process.id), **verified}]}
        ),
    )

    with patch.object(service.process_rpc, "LIVE_TIMEOUT_SECONDS", 0.05):
        result = await service.process_manager.stop_process(workspace.id, process.id)

    assert result.status == expected
    process.refresh_from_db()
    assert process.status == expected
    assert sent.count("process_stop") == stops


async def test_stop_hides_processes_of_other_workspaces(
    service, workspace, runner, user
):
    other = _running(
        service,
        create_workspace(
            runner=runner, created_by=user, status=WorkspaceStatus.RUNNING
        ),
    )

    for process_id in (other.id, uuid.uuid4()):
        with pytest.raises(NotFoundError):
            await service.process_manager.stop_process(workspace.id, process_id)


async def test_listing_reads_the_database_unless_asked_to_reconcile(service, workspace):
    process = _running(service, workspace)
    definition = _definition(workspace)
    sent = _runner_answers(
        service,
        workspace,
        process_list={
            "processes": [{"process_id": str(process.id), "status": "running"}]
        },
    )

    cached = await service.process_manager.list_processes(workspace.id, live=False)
    assert sent == []
    live = await service.process_manager.list_processes(workspace.id)

    assert sent == ["process_list"]
    for rows in (cached, live):
        assert {row.id: row.status for row in rows} == {
            process.id: ProcessStatus.RUNNING,
            definition.id: ProcessStatus.EXITED,
        }


def test_reconcile_applies_exits_and_defers_missing_processes_to_verify(
    service, workspace, pushes
):
    exited, missing = _running(service, workspace), _running(service, workspace)
    unconfirmed = _running(service, workspace, pid=None)
    definition = _definition(workspace)

    changed, vanished = service.process_state.reconcile_workspace_processes(
        str(workspace.id),
        [{"process_id": str(exited.id), "status": "exited", "exit_code": 3}],
    )

    assert changed == [exited.id]
    assert [row.id for row in vanished] == [missing.id]
    exited.refresh_from_db()
    assert (exited.status, exited.exit_code) == (ProcessStatus.EXITED, 3)
    assert [push[0] for push in pushes] == ["process:status_changed"]
    for row in (missing, unconfirmed, definition):
        status = row.status
        row.refresh_from_db()
        assert row.status == status


def test_heartbeat_stashes_vanished_processes_for_an_async_verify(
    service, runner, workspace
):
    process = _running(service, workspace)

    with patch.object(
        service.heartbeat_reconciler, "auto_stop_inactive_workspaces", AsyncMock()
    ):
        service.heartbeat_reconciler.handle_heartbeat(
            runner=runner,
            workspaces=[
                {
                    "workspace_id": str(workspace.id),
                    "status": "running",
                    "processes": [],
                }
            ],
        )

    process.refresh_from_db()
    assert process.status == ProcessStatus.RUNNING
    stash = service.heartbeat_reconciler.pending_process_verify[str(workspace.id)]
    assert [row.id for row in stash] == [process.id]


@pytest.mark.parametrize(
    ("verified", "status", "pid"),
    [
        ({"status": "running", "pid": 9999}, ProcessStatus.RUNNING, 9999),
        ({"status": "exited", "exit_code": 3}, ProcessStatus.EXITED, 4242),
        (None, ProcessStatus.RUNNING, 4242),
    ],
    ids=["reattached", "exited", "timeout"],
)
async def test_reverify_applies_only_runner_confirmed_states(
    service, workspace, pushes, verified, status, pid
):
    process = _running(service, workspace)
    _runner_answers(
        service,
        workspace,
        process_verify=(
            None
            if verified is None
            else {"processes": [{"process_id": str(process.id), **verified}]}
        ),
    )

    with patch.object(service.process_rpc, "LIVE_TIMEOUT_SECONDS", 0.05):
        changed = await service.process_state.reverify_vanished_processes(
            workspace.id, [process]
        )

    assert changed == ([] if verified is None else [process.id])
    process.refresh_from_db()
    assert (process.status, process.pid) == (status, pid)


async def test_offline_runner_drains_the_verify_stash_without_changes(
    service, runner, workspace
):
    process = _running(service, workspace)
    service.heartbeat_reconciler.pending_process_verify[str(workspace.id)] = [process]
    runner.sid = ""
    runner.save(update_fields=["sid"])

    changed = await service.heartbeat_reconciler.reconcile_vanished_processes(runner)

    assert changed == []
    assert service.heartbeat_reconciler.pending_process_verify == {}
    process.refresh_from_db()
    assert process.status == ProcessStatus.RUNNING


def test_unconfirmed_starts_fail_only_once_stale(service, workspace, pushes):
    stale, fresh = (
        _running(service, workspace, None),
        _running(service, workspace, None),
    )
    WorkspaceProcess.objects.filter(id=stale.id).update(
        started_at=timezone.now() - timedelta(hours=1)
    )

    assert service.process_state.sweep_unconfirmed_processes(str(workspace.id)) == [
        stale.id
    ]
    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert (stale.status, fresh.status) == (ProcessStatus.FAILED, ProcessStatus.RUNNING)


@pytest.mark.parametrize(
    ("task_type", "handler"),
    [
        (TaskType.STOP_WORKSPACE, "handle_workspace_stopped"),
        (TaskType.REMOVE_WORKSPACE, "handle_workspace_removed"),
    ],
)
def test_stopping_or_removing_a_workspace_kills_its_processes(
    service, runner, workspace, task_type, handler
):
    process = _running(service, workspace)
    task = Task.objects.create(runner=runner, workspace=workspace, type=task_type)

    getattr(service.workspace_results, handler)(
        str(task.id), str(workspace.id), runner_id=str(runner.id)
    )

    process.refresh_from_db()
    assert process.status == ProcessStatus.KILLED
    assert process.ended_at is not None


def _rpc_service(transport=None, ownership=None) -> ProcessRpc:
    """The process RPC alone, with a real reply registry."""
    return ProcessRpc(
        ownership=ownership or Mock(),
        rpc_registry=RpcRegistryService(),
        runner_transport=transport or AsyncMock(),
    )


def _sent_payload(rpc: AsyncMock) -> dict[str, object]:
    """The payload of the last process RPC the service sent."""
    assert rpc.await_args is not None
    return rpc.await_args.kwargs["payload"]


@pytest.mark.parametrize("failure", ["timeout", "transport", "cancel"])
async def test_unsuccessful_delivery_leaves_no_pending_request(failure):
    transport = AsyncMock()
    service = _rpc_service(transport)
    pending = []

    async def deliver(*_args):
        pending.append(service.rpc_registry.process_pending["request"].future)
        if failure == "transport":
            raise RuntimeError("connection lost")
        if failure == "cancel":
            raise asyncio.CancelledError()

    transport.emit_to_runner.side_effect = deliver
    expected = {
        "timeout": ConflictError,
        "transport": RuntimeError,
        "cancel": asyncio.CancelledError,
    }[failure]

    with pytest.raises(expected):
        await service.call(
            request_id="request",
            event=runner_events.HARNESS_PROCESS_LIST,
            payload={"workspace_id": str(uuid.uuid4()), "request_id": "request"},
            runner=Runner(id=uuid.uuid4()),
            budget_seconds=0.001,
        )

    assert service.rpc_registry.process_pending == {}
    assert pending[0].cancelled()


@pytest.mark.parametrize(
    "mismatch", ["workspace", "operation", "runner", "no_workspace", "bad_workspace"]
)
async def test_replies_must_match_the_request_context(mismatch):
    """Another reply on the same runner cannot settle the wrong operation."""
    ownership = Mock()
    service = _rpc_service(ownership=ownership)
    runner_id, workspace_id = str(uuid.uuid4()), str(uuid.uuid4())
    future = asyncio.get_running_loop().create_future()
    service.rpc_registry.process_pending["request"] = PendingProcessRequest(
        future, workspace_id, "harness:process_start_result", runner_id
    )
    ownership.validate_harness_workspace_runner.return_value = True
    event, sender = "harness:process_start_result", runner_id
    payload: dict[str, object] = {
        "request_id": "request",
        "workspace_id": workspace_id,
        "pid": 123,
    }
    if mismatch == "workspace":
        payload["workspace_id"] = str(uuid.uuid4())
    elif mismatch == "operation":
        event = "harness:process_stop_result"
    elif mismatch == "runner":
        sender = str(uuid.uuid4())
    else:
        payload["workspace_id"] = None if mismatch == "no_workspace" else "not-a-uuid"

    assert not service.handle_reply(event, dict(payload), runner_id=sender)
    assert not future.done()
    ownership.validate_harness_workspace_runner.assert_not_called()

    payload["workspace_id"] = workspace_id
    assert service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert future.result()["pid"] == 123


async def test_replies_need_the_workspace_owner_and_a_live_waiter():
    ownership = Mock()
    service = _rpc_service(ownership=ownership)
    future = asyncio.get_running_loop().create_future()
    workspace_id, runner_id = str(uuid.uuid4()), str(uuid.uuid4())
    service.rpc_registry.process_pending["request"] = PendingProcessRequest(
        future, workspace_id, "harness:process_start_result", runner_id
    )
    payload = {"request_id": "request", "workspace_id": workspace_id}
    ownership.validate_harness_workspace_runner.return_value = False

    assert not service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert not future.done()
    ownership.validate_harness_workspace_runner.return_value = True
    assert service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert future.result() is payload
    assert not service.handle_reply("harness:process_start_result", payload)
