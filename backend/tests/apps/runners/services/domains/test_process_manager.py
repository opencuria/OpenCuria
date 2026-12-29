"""Background processes: start/restart/stop commands and their listing."""

from __future__ import annotations

import asyncio
import copy
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from django.db import IntegrityError

from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.services.domains.process_manager import ProcessLaunch
from common.exceptions import ConflictError, NotFoundError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_runner, create_workspace, take_away
from tests.apps.runners.services.domains.process_fixtures import (
    process_definition,
    runner_answers,
    running_process,
)
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)
NOT_FOUND = {"stopped": False, "error": "Background process abc not found"}


@pytest.fixture
def pushes(service) -> list[tuple[object, ...]]:
    pushes: list[tuple[object, ...]] = []
    service.frontend_bus.forward_to_frontend = lambda *args: pushes.append(args)
    return pushes


async def test_start_persists_the_runner_pid_and_announces_it(
    service, workspace, user, pushes
):
    runner_answers(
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
    definition = process_definition(workspace)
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


async def test_only_new_previews_are_warmed_up(service, workspace, user, settings):
    settings.PUBLIC_URL = "https://oc.test"
    settings.PREVIEW_DOMAIN = "preview.oc.test"
    service.process_rpc.call = AsyncMock(return_value={"pid": 2121})
    manager = service.process_manager
    manager.preview_hosts = Mock()
    launch = ProcessLaunch(command="npm run dev", name="web", workdir="/workspace")

    started = await manager.start_process(workspace.id, launch, user=user)
    manager.preview_hosts.warm_up.assert_called_once_with(started.preview_key)

    # The preview and its certificate stay while the process restarts.
    again = await manager.start_process(workspace.id, launch, user=user)
    await manager.restart_process(workspace.id, "web", user=user)
    assert again.preview_key == started.preview_key
    manager.preview_hosts.warm_up.assert_called_once()

    # A definition restored from an image gets its preview with its first run.
    definition = process_definition(workspace)
    restored = await manager.restart_process(workspace.id, definition.id, user=user)
    manager.preview_hosts.warm_up.assert_called_with(restored.preview_key)


async def test_a_concurrent_create_restarts_the_winner_at_run_one(
    service, workspace, user, pushes
):
    winner = process_definition(workspace, name="race-winner")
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
    definition = process_definition(workspace)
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
    runner_answers(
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
    foreign = create_runner(workspace.organization)
    runner_answers(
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
    process = running_process(service, workspace)
    sent = runner_answers(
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
    process = running_process(service, workspace)
    stopped = {"process_id": str(process.id), "stopped": True, "status": "killed"}
    sent = runner_answers(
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
    other = running_process(
        service,
        create_workspace(
            runner=runner, created_by=user, status=WorkspaceStatus.RUNNING
        ),
    )

    for process_id in (other.id, uuid.uuid4()):
        with pytest.raises(NotFoundError):
            await service.process_manager.stop_process(workspace.id, process_id)


async def test_listing_reads_the_database_unless_asked_to_reconcile(service, workspace):
    process = running_process(service, workspace)
    definition = process_definition(workspace)
    sent = runner_answers(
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


def test_heartbeat_stashes_vanished_processes_for_an_async_verify(
    service, runner, workspace
):
    process = running_process(service, workspace)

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


async def test_offline_runner_drains_the_verify_stash_without_changes(
    service, runner, workspace
):
    process = running_process(service, workspace)
    service.heartbeat_reconciler.pending_process_verify[str(workspace.id)] = [process]
    runner.sid = ""
    runner.save(update_fields=["sid"])

    changed = await service.heartbeat_reconciler.reconcile_vanished_processes(runner)

    assert changed == []
    assert service.heartbeat_reconciler.pending_process_verify == {}
    process.refresh_from_db()
    assert process.status == ProcessStatus.RUNNING


def _sent_payload(rpc: AsyncMock) -> dict[str, object]:
    """The payload of the last process RPC the service sent."""
    assert rpc.await_args is not None
    return rpc.await_args.kwargs["payload"]


@pytest.mark.parametrize(("away", "stops"), [(1, 1), (301, 0)])
async def test_a_chat_cleans_up_after_a_short_absence_of_the_runner(
    service, workspace, settings, away, stops
):
    """What it started must not run on because the runner restarted just then."""
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    take_away(workspace.runner, seconds=away)
    row = SimpleNamespace(id=uuid.uuid4())
    service.process_manager.processes = Mock(
        list_running_session_processes=Mock(return_value=[row])
    )
    service.process_state.stop_running = AsyncMock(return_value=row)

    stopped = await service.process_manager.stop_session_processes(
        workspace.id, uuid.uuid4()
    )

    assert len(stopped) == service.process_state.stop_running.await_count == stops


async def test_a_failed_session_cleanup_stop_is_logged_by_error_type_only(
    service, workspace
):
    row = SimpleNamespace(id=uuid.uuid4())
    service.process_manager.processes = Mock(
        list_running_session_processes=Mock(return_value=[row])
    )
    service.process_state.stop_running = AsyncMock(
        side_effect=RuntimeError(f"runner said {SECRET}")
    )

    with rendered_logs() as logs:
        stopped = await service.process_manager.stop_session_processes(
            workspace.id, uuid.uuid4()
        )

    assert stopped == []
    logs.assert_type_only("session process cleanup stop failed")
