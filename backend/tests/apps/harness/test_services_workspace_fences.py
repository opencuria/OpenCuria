"""Workspace fences on harness actions: reservations, edits, live work, history."""

import pytest
from asgiref.sync import sync_to_async

from apps.harness.access.runner_accessor import create_harness_accessor
from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.models.sessions import HarnessSession, HarnessSessionStatus
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.settings import SessionSettingsService
from apps.runners.models.workspaces import Workspace
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation


def session_for(workspace, *, parent=None):
    """Create a persisted chat without starting a provider."""
    return HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
        parent_id=parent.id if parent else None,
    )


def reserve(session, *, scheduled=False):
    """Admit a run of *session* that stores nothing else."""
    return bool(
        HarnessService().reserve_run(session, lambda: True, scheduled=scheduled)
    )


@pytest.mark.django_db
@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("scheduled", [False, True])
def test_capture_blocks_all_run_reservations(harness_workspace, child, scheduled):
    root = session_for(harness_workspace)
    session = session_for(harness_workspace, parent=root) if child else root
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    if scheduled:
        assert not reserve(session, scheduled=True)
    else:
        with pytest.raises(ConflictError, match="capturing image"):
            reserve(session)
    session.refresh_from_db()
    assert session.status == "idle"


@pytest.mark.django_db
def test_manual_roots_and_children_remain_concurrent(harness_workspace):
    root = session_for(harness_workspace)
    child = session_for(harness_workspace, parent=root)
    second = session_for(harness_workspace)
    for session in (root, child, second):
        assert reserve(session)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "action", ["set_mode", "set_model", "set_reasoning_effort", "update_title"]
)
def test_session_mutations_reload_workspace_fence(harness_workspace, action):
    service = SessionSettingsService()
    session = session_for(harness_workspace)
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    with pytest.raises(ConflictError):
        getattr(service, action)(session.id, "plan")
    with pytest.raises(ConflictError):
        HarnessService().create_session(
            NewSession(
                workspace_id=harness_workspace.id,
                organization_id=session.organization_id,
                prompt="new chat",
            ),
        )


@pytest.mark.django_db
def test_saved_history_and_navigation_allowed_during_capture(harness_workspace):
    session = session_for(harness_workspace)
    HarnessMessageRepository.create(session_id=session.id, role="user", content="saved")
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    service = ConversationService()
    assert service.get_session(session.id).id == session.id
    assert service.read_timeline(session.id)[0][0].timeline_content == "saved"
    assert service.list_sessions(harness_workspace.id)
    ConversationService().mark_session_read(session.id)


@pytest.mark.django_db(transaction=True)
async def test_accessor_factory_and_live_emit_recheck_fence(harness_workspace):
    from tests.apps.harness.support.fakes import RecordingRunnerService

    transport = RecordingRunnerService()
    accessor = await create_harness_accessor(transport, str(harness_workspace.id))
    await accessor.list_dir("/workspace")
    await sync_to_async(Workspace.objects.filter(id=harness_workspace.id).update)(
        active_operation="capturing_image"
    )
    emitted = len(transport.emitted)
    with pytest.raises(ConflictError):
        await accessor.list_dir("/workspace")
    assert len(transport.emitted) == emitted
    with pytest.raises(ConflictError):
        await create_harness_accessor(transport, str(harness_workspace.id))


@pytest.mark.django_db
def test_reservation_uses_runner_then_workspace_lock(harness_workspace, monkeypatch):
    """A fence claimed at the shared runner boundary cannot be bypassed."""
    from apps.runners.repositories import workspace_operations

    original_lock = workspace_operations.lock_runner
    session = session_for(harness_workspace)

    def capture_at_lock(runner_id):
        runner = original_lock(runner_id)
        Workspace.objects.filter(id=harness_workspace.id).update(
            active_operation="capturing_image"
        )
        return runner

    monkeypatch.setattr(workspace_operations, "lock_runner", capture_at_lock)
    with pytest.raises(ConflictError):
        reserve(session)
    assert HarnessSession.objects.get(id=session.id).status == "idle"


@pytest.mark.django_db
@pytest.mark.parametrize("scheduled", [False, True])
def test_unresolved_fence_blocks_reservation(harness_workspace, scheduled):
    from apps.runners.models.workspaces import Task

    session = session_for(harness_workspace)
    task = Task.objects.create(
        runner=harness_workspace.runner,
        workspace=harness_workspace,
        type="stop_workspace",
        status="failed",
    )
    Workspace.objects.filter(id=harness_workspace.id).update(current_task=task)
    with pytest.raises(ConflictError, match="recovery is waiting"):
        reserve(session, scheduled=scheduled)
    assert HarnessSession.objects.get(id=session.id).status == "idle"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "fence",
    [
        {"active_operation": "capturing_image"},
        {"active_operation": "resetting"},
        {"active_operation": "updating"},
        {"status": "failed"},
        {"current_task": "failed-stop"},
    ],
)
def test_interaction_target_applies_the_interaction_fence(harness_workspace, fence):
    """The routing read fences like ensure_interactions_available, unless skipped."""
    from apps.runners.models.workspaces import Task
    from apps.runners.services.workspace_admission import WorkspaceAdmissionService

    if "current_task" in fence:
        fence = {
            "current_task": Task.objects.create(
                runner=harness_workspace.runner,
                workspace=harness_workspace,
                type="stop_workspace",
                status="failed",
            )
        }
    admission = WorkspaceAdmissionService()
    open_target = admission.interaction_target(harness_workspace.id)
    assert open_target is not None
    assert open_target.runner.sid
    Workspace.objects.filter(id=harness_workspace.id).update(**fence)
    with pytest.raises(ConflictError):
        admission.ensure_interactions_available(harness_workspace.id)
    with pytest.raises(ConflictError):
        admission.interaction_target(harness_workspace.id)
    target = admission.interaction_target(harness_workspace.id, fenced=False)
    assert target is not None
    assert target.runner_id == harness_workspace.runner_id


@pytest.mark.django_db(transaction=True)
async def test_pending_question_cannot_resume_during_capture(harness_workspace):
    from apps.harness.repositories.interactions import QuestionRequestRepository

    session = session_for(harness_workspace)
    question = QuestionRequestRepository.create(
        session_id=session.id,
        organization_id=session.organization_id,
        questions=[{"question": "Continue?"}],
    )
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    with pytest.raises(ConflictError):
        await HarnessService().interactions.resolve_question(
            session=session, question_id=question.id, answers=["yes"]
        )
    question.refresh_from_db()
    assert question.status == "pending"


@pytest.mark.django_db
@pytest.mark.parametrize("child", [False, True])
def test_mode_change_preserves_inbox_notifications_and_capture_guard(
    harness_workspace, monkeypatch, child
):
    """Blocked changes never publish; permitted root changes refresh the inbox."""
    root = session_for(harness_workspace)
    session = session_for(harness_workspace, parent=root) if child else root
    service = SessionSettingsService()
    notifications = []
    monkeypatch.setattr(service.events, "emit_sync", notifications.append)
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    with pytest.raises(ConflictError):
        service.set_mode(session.id, "plan")
    session.refresh_from_db()
    assert session.mode == "build"
    assert notifications == []

    Workspace.objects.filter(id=harness_workspace.id).update(active_operation=None)
    updated = service.set_mode(session.id, "plan")
    assert updated.mode == "plan"
    assert notifications == ([] if child else [harness_workspace.id])


@pytest.mark.django_db(transaction=True)
async def test_nested_abort_settles_before_capture_and_blocks_child_resume(
    harness_workspace,
):
    """Dev tree cancellation releases feature capture only after every run settles."""
    from apps.runners.services.capture import CaptureService
    from tests.apps.harness.support.subagents import (
        NestedProvider,
        assert_user_abort,
        checkpoint,
        recording_service,
        start,
        tree,
    )

    Workspace.objects.filter(id=harness_workspace.id).update()
    provider = NestedProvider()
    service, _, _ = recording_service(provider)
    root = session_for(harness_workspace)
    _, task = await start(service, root)
    try:
        await checkpoint(provider.grandchild_entered)
        sessions = tree(root)
        with pytest.raises(ConflictError, match="agent is active"):
            await sync_to_async(CaptureService.allocate)(
                harness_workspace.id,
                "blocked capture",
                has_busy_agent=HarnessSessionRepository.has_busy_for_workspace,
            )
        await service.abort_run(root.id)
        assert_user_abort(service, sessions)
        await sync_to_async(CaptureService.allocate)(
            harness_workspace.id,
            "after tree abort",
            has_busy_agent=HarnessSessionRepository.has_busy_for_workspace,
        )
        leaf = sessions[-1]
        before = HarnessMessageRepository.list_for_session(leaf.id)
        with pytest.raises(ConflictError, match="capturing image"):
            await service.start_run(leaf, "resume", StartRunOptions(max_depth=2))
        assert HarnessMessageRepository.list_for_session(leaf.id) == before
        assert not service.run_registry.records
    finally:
        if not task.done():
            await service.abort_run(root.id)


@pytest.mark.django_db(transaction=True)
async def test_capture_between_abort_join_and_gate_cleanup_keeps_tree_cleanup(
    harness_workspace, monkeypatch
):
    """A capture winning after idle must not strand a stopped child's user gates."""
    from apps.harness.permissions.repositories import PermissionRequestRepository
    from apps.harness.repositories.interactions import QuestionRequestRepository
    from apps.runners.services.capture import CaptureService
    from tests.apps.harness.support.subagents import (
        NestedProvider,
        assert_user_abort,
        checkpoint,
        recording_service,
        start,
        tree,
    )

    Workspace.objects.filter(id=harness_workspace.id).update()
    provider = NestedProvider()
    service, _, _ = recording_service(provider)
    root = session_for(harness_workspace)
    _, task = await start(service, root)
    captured = []
    original_reject = service.interactions.reject_pending
    try:
        await checkpoint(provider.grandchild_entered)
        sessions = tree(root)
        leaf = sessions[-1]
        permission = PermissionRequestRepository.create(
            organization_id=leaf.organization_id,
            session_id=leaf.id,
            workspace_id=leaf.workspace_id,
            tool="bash",
            pattern="echo approved",
        )
        question = QuestionRequestRepository.create(
            session_id=leaf.id,
            organization_id=leaf.organization_id,
            questions=[{"question": "Continue?"}],
        )

        async def reject_after_capture(session):
            if session.id == root.id:
                assert not HarnessSession.objects.filter(
                    workspace=harness_workspace, status="busy"
                ).exists()
                captured.append(
                    await sync_to_async(CaptureService.allocate)(
                        harness_workspace.id,
                        "during stop cleanup",
                        has_busy_agent=HarnessSessionRepository.has_busy_for_workspace,
                    )
                )
            await original_reject(session)

        monkeypatch.setattr(
            service.interactions, "reject_pending", reject_after_capture
        )
        await service.abort_run(root.id)
        assert len(captured) == 1
        assert_user_abort(service, sessions)
        permission.refresh_from_db()
        question.refresh_from_db()
        assert permission.status == "rejected"
        assert question.status == "rejected"
        # Only already-authorized internal cleanup is allowed through the fence.
        with pytest.raises(ConflictError, match="capturing image"):
            await service.abort_run(leaf.id)
    finally:
        if not task.done():
            await service.abort_run(root.id)


def test_scheduled_run_admission_rejects_active_workspace_lifecycle_operation(
    harness_workspace,
):
    workspace = harness_workspace
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
    )
    workspace.active_operation = WorkspaceOperation.STOPPING
    workspace.save(update_fields=["active_operation"])

    assert not reserve(session, scheduled=True)
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.IDLE


def test_scheduled_run_admission_accepts_idle_running_workspace(harness_workspace):
    workspace = harness_workspace
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
    )

    assert reserve(session, scheduled=True)
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.BUSY
