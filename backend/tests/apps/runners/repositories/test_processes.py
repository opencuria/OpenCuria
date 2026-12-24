"""Workspace process persistence: lifecycle fences, name scopes, restarts and cleanup."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import WorkspaceStateError
from apps.runners.models.workspaces import Task, WorkspaceProcess
from apps.runners.repositories.processes import (
    NewProcess,
    PreviewFacts,
    ProcessRestart,
    StoredProcess,
    WorkspaceProcessRepository,
)
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation

pytestmark = pytest.mark.django_db

repo = WorkspaceProcessRepository
SESSION, OTHER_SESSION = uuid.uuid4(), uuid.uuid4()


def _start(
    workspace,
    name: str = "web",
    *,
    command: str = "npm start",
    workdir: str = "/workspace",
    kind: str = "persistent",
    session_id: uuid.UUID | None = None,
    created_by=None,
) -> WorkspaceProcess:
    return repo.create(
        NewProcess(
            process_id=uuid.uuid4(),
            workspace=workspace,
            command=command,
            workdir=workdir,
            name=name,
            kind=kind,
            session_id=session_id,
            created_by=created_by,
        )
    )


def test_a_started_process_runs_with_defaults(workspace, user):
    process = _start(workspace, created_by=user, workdir="")
    assert (process.status, process.kind, process.workdir, process.run_count) == (
        "running",
        "persistent",
        "/workspace",
        1,
    )
    assert repo.get_by_id(process.id) == process
    assert repo.get_for_workspace(process.id, workspace.id) == process
    assert repo.get_for_workspace(process.id, uuid.uuid4()) is None


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"active_operation": WorkspaceOperation.STOPPING}, ConflictError),
        ({"status": "stopped"}, WorkspaceStateError),
    ],
)
def test_processes_start_only_on_settled_running_workspaces(workspace, fields, error):
    for name, value in fields.items():
        setattr(workspace, name, value)
    workspace.save(update_fields=list(fields))
    with pytest.raises(error):
        _start(workspace)
    assert not WorkspaceProcess.objects.exists()


def test_an_unverified_lifecycle_outcome_blocks_starts(workspace, runner):
    workspace.current_task = Task.objects.create(runner=runner, type="stop_workspace")
    workspace.save(update_fields=["current_task"])
    with pytest.raises(ConflictError, match="outcome unresolved"):
        _start(workspace)


def test_names_resolve_persistent_rows_unless_a_temp_session_is_named(workspace):
    persistent = _start(workspace)
    temp = _start(workspace, kind="temp", session_id=SESSION)
    assert repo.get_by_name(workspace.id, "web") == persistent
    assert repo.get_by_name(workspace.id, "Web") is None
    assert (
        repo.get_by_name(workspace.id, "web", kind="temp", session_id=SESSION) == temp
    )
    assert (
        repo.get_by_name(workspace.id, "web", kind="temp", session_id=OTHER_SESSION)
        is None
    )
    assert repo.get_temp_by_name(workspace.id, "web", SESSION) == temp
    assert repo.get_temp_by_name(workspace.id, "web", OTHER_SESSION) is None


def test_a_restart_reuses_the_row_for_the_next_run_only(workspace, user):
    process = _start(workspace, session_id=SESSION)
    repo.mark_finished(process.id, status=ProcessStatus.EXITED, exit_code=1)
    repo.update_status(process.id, status=ProcessStatus.EXITED, pid=41, log_path="/l1")
    restart = ProcessRestart(command="npm run dev", workdir="", run_count=2)
    assert repo.update_for_restart(process.id, restart) == 1
    process.refresh_from_db()
    assert (process.command, process.workdir, process.status) == (
        "npm run dev",
        "/workspace",
        "running",
    )
    assert (process.pid, process.exit_code, process.ended_at, process.log_path) == (
        None,
        None,
        None,
        "",
    )
    assert (process.run_count, process.session_id) == (2, SESSION)
    with pytest.raises(ConflictError, match="changed during start"):
        repo.update_for_restart(process.id, ProcessRestart("x", "/w", run_count=3))
    repo.mark_finished(process.id, status=ProcessStatus.EXITED)
    with pytest.raises(ConflictError, match="changed during start"):
        repo.update_for_restart(process.id, ProcessRestart("x", "/w", run_count=2))
    other = uuid.uuid4()
    repo.update_for_restart(
        process.id,
        ProcessRestart("x", "/w", run_count=3, created_by=user, session_id=other),
    )
    process.refresh_from_db()
    assert (process.created_by_id, process.session_id) == (user.id, other)


def test_lists_filter_kinds_running_rows_and_sessions(workspace):
    web = _start(workspace)
    temp = _start(workspace, "build", kind="temp", session_id=SESSION)
    done = _start(workspace, "lint", kind="temp", session_id=SESSION)
    repo.mark_finished(done.id, status=ProcessStatus.EXITED)
    assert set(repo.list_by_workspace(workspace.id)) == {web, temp, done}
    assert set(repo.list_by_workspace(workspace.id, kinds=("temp",))) == {temp, done}
    assert set(
        repo.list_by_workspace(workspace.id, kinds=("temp",), running_only=True)
    ) == {temp}
    assert set(repo.list_running_by_workspace(workspace.id)) == {web, temp}
    assert set(repo.list_running_session_processes(workspace.id, SESSION)) == {temp}
    assert not repo.list_running_session_processes(
        workspace.id, SESSION, kind="persistent"
    ).exists()


def test_stored_states_are_read_by_workspace_and_kind(
    workspace, stopped_workspace, django_assert_num_queries
):
    web = _start(workspace)
    repo.update_status(web.id, status="running", pid=1200)
    _start(workspace, "build", kind="temp", session_id=SESSION)
    with django_assert_num_queries(1):
        stored = repo.list_stored(workspace.id, kinds=("persistent",))
    assert stored == [
        StoredProcess(web.id, "web", "persistent", "running", 1200, None, web.log_path)
    ]
    both = repo.list_stored(workspace.id, kinds=("persistent", "temp"))
    assert {row.name for row in both} == {"web", "build"}
    assert repo.list_stored(stopped_workspace.id, kinds=("persistent",)) == []


def test_previews_name_persistent_processes_only(workspace, django_assert_num_queries):
    web = _start(workspace)
    temp = _start(workspace, "build", kind="temp", session_id=SESSION)
    repo.set_preview_key(web.id, "a" * 16)
    WorkspaceProcess.objects.filter(id=web.id).update(preview_port=8100)
    WorkspaceProcess.objects.filter(id=temp.id).update(
        preview_key="b" * 16, preview_port=8101
    )
    facts = PreviewFacts(
        "a" * 16, 8100, web.id, "web", workspace.id, workspace.organization_id
    )
    with django_assert_num_queries(1):
        assert repo.preview_facts(key="a" * 16) == facts
    assert repo.preview_facts(port=8100) == facts
    assert repo.preview_facts(key="b" * 16) is None
    assert repo.preview_facts(port=8101) is None
    assert repo.preview_facts() is None


def test_killing_ends_only_running_processes(workspace):
    running = _start(workspace)
    finished = _start(workspace, "old")
    repo.mark_finished(finished.id, status=ProcessStatus.EXITED, exit_code=0)
    assert repo.mark_processes_killed(workspace.id, status=ProcessStatus.KILLED) == 1
    running.refresh_from_db()
    finished.refresh_from_db()
    assert (running.status, finished.status, finished.exit_code) == (
        "killed",
        "exited",
        0,
    )
    assert running.ended_at is not None


def test_definitions_snapshot_persistent_configuration_only(runner, user, workspace):
    _start(workspace, "web", command="npm start", workdir="/app")
    _start(workspace, "api", command="uv run api")
    _start(workspace, "tmp", kind="temp", session_id=SESSION)
    definitions = repo.snapshot_definitions(workspace.id)
    assert definitions == [
        {"name": "api", "command": "uv run api", "workdir": "/workspace"},
        {"name": "web", "command": "npm start", "workdir": "/app"},
    ]


def test_deletes_are_scoped_and_fenced(workspace, stopped_workspace):
    process = _start(workspace)
    assert repo.delete_for_workspace(process.id, stopped_workspace.id) == 0
    assert repo.delete_for_workspace(process.id, workspace.id) == 1
    other = _start(workspace, "api")
    workspace.active_operation = WorkspaceOperation.RESETTING
    workspace.save(update_fields=["active_operation"])
    with pytest.raises(ConflictError):
        repo.delete_for_workspace(other.id, workspace.id)
    assert repo.delete(other.id) == 1
    assert repo.delete(other.id) == 0
