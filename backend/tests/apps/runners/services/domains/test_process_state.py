"""Persisted process state: stop outcomes, runner verification and reconciliation."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from django.utils import timezone

from apps.runners.enums import ProcessStatus, TaskType
from apps.runners.models.workspaces import Task, WorkspaceProcess
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.process_state import ProcessStateService
from common.exceptions import ConflictError
from tests.apps.runners.services.domains.process_fixtures import (
    process_definition,
    runner_answers,
    running_process,
)
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def process_state(service: RunnerService) -> ProcessStateService:
    """The process state domain of the RunnerService under test."""
    return service.process_state


@pytest.fixture
def pushes(service) -> list[tuple[object, ...]]:
    pushes: list[tuple[object, ...]] = []
    service.frontend_bus.forward_to_frontend = lambda *args: pushes.append(args)
    return pushes


def test_reconcile_applies_exits_and_defers_missing_processes_to_verify(
    service, process_state, workspace, pushes
):
    exited, missing = (
        running_process(service, workspace),
        running_process(service, workspace),
    )
    unconfirmed = running_process(service, workspace, pid=None)
    definition = process_definition(workspace)

    changed, vanished = process_state.reconcile_workspace_processes(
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
    service, process_state, workspace, pushes, verified, status, pid
):
    process = running_process(service, workspace)
    runner_answers(
        service,
        workspace,
        process_verify=(
            None
            if verified is None
            else {"processes": [{"process_id": str(process.id), **verified}]}
        ),
    )

    with patch.object(service.process_rpc, "LIVE_TIMEOUT_SECONDS", 0.05):
        changed = await process_state.reverify_vanished_processes(
            workspace.id, [process]
        )

    assert changed == ([] if verified is None else [process.id])
    process.refresh_from_db()
    assert (process.status, process.pid) == (status, pid)


def test_unconfirmed_starts_fail_only_once_stale(
    service, process_state, workspace, pushes
):
    stale, fresh = (
        running_process(service, workspace, None),
        running_process(service, workspace, None),
    )
    WorkspaceProcess.objects.filter(id=stale.id).update(
        started_at=timezone.now() - timedelta(hours=1)
    )

    assert process_state.sweep_unconfirmed_processes(str(workspace.id)) == [stale.id]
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
    process = running_process(service, workspace)
    task = Task.objects.create(runner=runner, workspace=workspace, type=task_type)

    getattr(service.workspace_results, handler)(
        str(task.id), str(workspace.id), runner_id=str(runner.id)
    )

    process.refresh_from_db()
    assert process.status == ProcessStatus.KILLED
    assert process.ended_at is not None


NOT_FOUND = {"stopped": False, "error": "Background process abc not found"}


@pytest.mark.parametrize(
    ("answer", "status", "exit_code"),
    [
        ({"stopped": True, "status": "exited", "exit_code": 0}, "exited", 0),
        ({"stopped": True, "status": "killed"}, "killed", None),
    ],
)
async def test_a_stop_records_how_the_process_ended(
    service, process_state, workspace, pushes, answer, status, exit_code
):
    process = running_process(service, workspace)
    runner_answers(service, workspace, process_stop=answer)
    stopped = await process_state.stop_running(workspace, process)
    assert (stopped.status, stopped.exit_code) == (status, exit_code)
    assert pushes[-1][0] == "process:status_changed"


async def test_a_runner_refusal_keeps_the_process_running(
    service, process_state, workspace
):
    process = running_process(service, workspace)
    runner_answers(service, workspace, process_stop={"error": "permission denied"})
    with pytest.raises(ConflictError, match="permission denied"):
        await process_state.stop_running(workspace, process)
    process.refresh_from_db()
    assert process.status == ProcessStatus.RUNNING


async def test_a_reattached_process_is_stopped_again(service, process_state, workspace):
    process = running_process(service, workspace)
    sent = runner_answers(
        service,
        workspace,
        process_stop=[NOT_FOUND, {"stopped": True, "status": "killed"}],
        process_verify={
            "processes": [{"process_id": str(process.id), "status": "running"}]
        },
    )
    stopped = await process_state.stop_running(workspace, process)
    assert sent == ["process_stop", "process_verify", "process_stop"]
    assert stopped.status == ProcessStatus.KILLED


@pytest.mark.parametrize(
    ("second_stop", "status"),
    [(NOT_FOUND, ProcessStatus.EXITED), ({"error": "busy"}, None)],
)
async def test_a_retried_stop_that_fails_again(
    service, process_state, workspace, second_stop, status
):
    process = running_process(service, workspace)
    runner_answers(
        service,
        workspace,
        process_stop=[NOT_FOUND, second_stop],
        process_verify={
            "processes": [{"process_id": str(process.id), "status": "running"}]
        },
    )
    if status is None:
        with pytest.raises(ConflictError, match="busy"):
            await process_state.stop_running(workspace, process)
        return
    stopped = await process_state.stop_running(workspace, process)
    assert stopped.status == status


async def test_an_unverifiable_unknown_process_stays_running(
    service, process_state, workspace
):
    process = running_process(service, workspace)
    runner_answers(service, workspace, process_stop=NOT_FOUND, process_verify=None)
    with patch.object(service.process_rpc, "LIVE_TIMEOUT_SECONDS", 0.05):
        kept = await process_state.stop_running(workspace, process)
    assert kept.status == ProcessStatus.RUNNING


async def test_verification_is_batched_and_skips_unconfirmed_rows(
    service, process_state, workspace
):
    confirmed = [running_process(service, workspace) for _ in range(3)]
    unconfirmed = running_process(service, workspace, pid=None)
    batches: list[int] = []

    def verify(payload):
        batches.append(len(payload["expected"]))
        return {
            "processes": [
                {"process_id": entry["process_id"], "status": "exited"}
                for entry in payload["expected"]
            ]
        }

    runner_answers(service, workspace, process_verify=verify)
    with patch.object(process_state, "VERIFY_BATCH_SIZE", 2):
        verified = await process_state.verify(workspace, [*confirmed, unconfirmed])
    assert batches == [2, 1]
    assert set(verified) == {str(process.id) for process in confirmed}
    assert await process_state.verify(workspace, [unconfirmed]) == {}


async def test_an_unavailable_verify_logs_the_error_type_only(
    service, process_state, workspace, monkeypatch
):
    process = running_process(service, workspace)
    failing = AsyncMock(side_effect=RuntimeError(f"runner said {SECRET}"))
    monkeypatch.setattr(process_state.rpc, "call", failing)

    with rendered_logs() as logs:
        assert await process_state.verify(workspace, [process]) == {}

    (line,) = [
        line
        for line in logs.json_lines.getvalue().splitlines()
        if "Process verify unavailable" in line
    ]
    assert line.count("RuntimeError") == 1
    assert SECRET not in logs.text


async def test_a_failed_batch_answers_nothing(service, process_state, workspace):
    first, second = (
        running_process(service, workspace),
        running_process(service, workspace),
    )
    runner_answers(service, workspace, process_verify={"error": "probe failed"})
    assert await process_state.verify(workspace, [first]) == {}
    runner_answers(
        service,
        workspace,
        process_verify=[
            {"processes": [{"process_id": str(first.id), "status": "exited"}]},
            {"processes": "garbage"},
        ],
    )
    with patch.object(process_state, "VERIFY_BATCH_SIZE", 1):
        assert await process_state.verify(workspace, [first, second]) == {}


async def test_a_single_refresh_marks_a_reported_exit(
    service, process_state, workspace, pushes
):
    process = running_process(service, workspace)
    runner_answers(
        service,
        workspace,
        process_get={"process": {"status": "unknown", "exit_code": 2}},
    )
    refreshed = await process_state.refresh_process(
        await WorkspaceProcess.objects.select_related("workspace__runner").aget(
            id=process.id
        )
    )
    assert (refreshed.status, refreshed.exit_code) == ("exited", 2)


async def test_a_listing_refresh_reconciles_verifies_and_sweeps(
    service, process_state, workspace
):
    exited = running_process(service, workspace)
    vanished = running_process(service, workspace)
    stale = running_process(service, workspace, pid=None)
    await WorkspaceProcess.objects.filter(id=stale.id).aupdate(
        started_at=timezone.now() - timedelta(hours=1)
    )
    runner_answers(
        service,
        workspace,
        process_list={
            "processes": [{"process_id": str(exited.id), "status": "exited"}]
        },
        process_verify={
            "processes": [{"process_id": str(vanished.id), "status": "unknown"}]
        },
    )
    await process_state.refresh_from_runner(workspace)
    statuses = {
        row.id: row.status
        async for row in WorkspaceProcess.objects.filter(workspace=workspace)
    }
    assert statuses == {
        exited.id: ProcessStatus.EXITED,
        vanished.id: ProcessStatus.EXITED,
        stale.id: ProcessStatus.FAILED,
    }


def test_killing_survives_a_harness_that_cannot_fail_its_streams(
    service, process_state, workspace, monkeypatch
):
    running_process(service, workspace)
    harness = Mock()
    harness.fail_streams.side_effect = RuntimeError("harness down")
    monkeypatch.setattr(process_state, "harness", lambda: harness)
    assert process_state.mark_processes_killed(str(workspace.id)) == 1
    assert process_state.mark_processes_killed(str(workspace.id)) == 0
    assert process_state.mark_processes_killed("not-a-uuid") == 0
