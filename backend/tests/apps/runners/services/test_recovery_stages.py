"""Independent recovery work progresses while failing stages remain unhealthy."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.repositories.deletion_progress import DeletionProgressRepository
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.services import recovery
from apps.runners.services.capture import CaptureService
from apps.runners.services.image_retention import ImageRetentionService
from apps.runners.services.infra.frontend_bus import FrontendBusService
from apps.runners.services.recovery import RecoveryService
from apps.runners.services.recreate import RecreateService


@pytest.fixture
def stages(monkeypatch):
    """Replace persistence boundaries; these tests never access a database."""
    boundaries = {
        "deletion": (DeletionProgressRepository, "tick"),
        "capture": (CaptureService, "tick"),
        "recreate": (RecreateService, "tick"),
        "retention": (ImageRetentionService, "tick"),
        "windows_licenses": (WindowsLicenseAdmission, "release_deleted"),
        "inventory": (InventoryRepository, "refresh_candidates"),
        "inspection": (OperationRepository, "list_for_inspection"),
        "commands": (OperationRepository, "candidates"),
    }
    mocks = {}
    for name, (owner, method) in boundaries.items():
        mocks[name] = Mock(return_value=[])
        monkeypatch.setattr(owner, method, mocks[name])
    command = SimpleNamespace(
        task_id="task",
        event="task:stop_workspace",
        task=SimpleNamespace(workspace_id=None, runner=SimpleNamespace(sid="runner")),
    )
    mocks["commands"].return_value = [command]
    monkeypatch.setattr(
        DeletionProgressRepository, "delivery_allowed", Mock(return_value=True)
    )
    monkeypatch.setattr(OperationRepository, "delivery_payload", Mock(return_value={}))
    monkeypatch.setattr(
        OperationRepository, "envelope", Mock(return_value={"operation_id": "task"})
    )
    return mocks


@pytest.mark.parametrize(
    "failing",
    [
        "deletion",
        "capture",
        "recreate",
        "retention",
        "windows_licenses",
        "inventory",
        "inspection",
        "commands",
    ],
)
async def test_failed_stage_does_not_starve_others_and_never_reports_healthy(
    stages, failing
):
    stages[failing].side_effect = RuntimeError("temporary stage failure")
    transport = AsyncMock()
    with pytest.raises(RuntimeError, match=f"stages failed: {failing}"):
        await RecoveryService().tick(transport)
    for boundary in stages.values():
        boundary.assert_called_once()
    if failing != "commands":
        transport.emit.assert_awaited_once_with(
            "task:stop_workspace", {"operation_id": "task"}, room="runner"
        )
    stages[failing].side_effect = None
    # The next healthy tick must recover without restarting the worker object.
    await RecoveryService().tick(transport)


async def test_notification_failure_does_not_block_other_results_or_delivery(
    stages, monkeypatch
):
    stages["capture"].return_value = [
        {"workspace_id": "first", "status": "running", "diagnostic": ""},
        {"workspace_id": "second", "status": "running", "diagnostic": ""},
    ]
    notification = Mock(side_effect=[ConnectionError("frontend unavailable"), None])
    monkeypatch.setattr(FrontendBusService, "forward_to_frontend", notification)
    completed = Mock()
    monkeypatch.setattr(FrontendBusService, "forward_workspace_operation", completed)
    transport = AsyncMock()
    with pytest.raises(RuntimeError, match="stages failed: notification"):
        await RecoveryService().tick(transport)
    assert notification.call_count == 2
    completed.assert_called_once_with("second", None)
    transport.emit.assert_awaited_once()


async def test_an_unknown_stored_event_fails_its_task_at_once(stages, monkeypatch):
    """A renamed event is never deliverable: no retries until intervention."""
    stages["commands"].return_value = [
        SimpleNamespace(
            task_id="old",
            event="task:renamed_operation",
            task=SimpleNamespace(workspace_id=None, runner=SimpleNamespace(sid="r")),
        ),
        stages["commands"].return_value[0],
    ]
    failed = Mock()
    monkeypatch.setattr(OperationRepository, "fail_unissued", failed)
    transport = AsyncMock()

    await RecoveryService().tick(transport)

    ((task, reason), _) = failed.call_args
    assert task is stages["commands"].return_value[0].task
    assert "task:renamed_operation" in reason
    transport.emit.assert_awaited_once()
    assert transport.emit.await_args.args[0] == "task:stop_workspace"


async def test_housekeeping_runs_on_the_first_tick_and_then_rarely(stages, monkeypatch):
    """Retention and licenses keep their own cadence; deliveries keep the tick's."""
    now = 1000.0
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(recovery, "time", clock)
    service = RecoveryService()
    transport = AsyncMock()

    for _ in range(3):
        await service.tick(transport)
    for name in ("retention", "windows_licenses"):
        assert stages[name].call_count == 1
    assert stages["commands"].call_count == transport.emit.await_count == 3

    now += recovery.HOUSEKEEPING_SECONDS
    await service.tick(transport)
    for name in ("retention", "windows_licenses"):
        assert stages[name].call_count == 2


async def test_failed_housekeeping_is_due_again_at_the_next_tick(stages):
    """A temporary failure does not postpone retention by its whole cadence."""
    service = RecoveryService()
    stages["retention"].side_effect = [RuntimeError("temporary"), []]

    with pytest.raises(RuntimeError, match="stages failed: retention"):
        await service.tick(AsyncMock())
    await service.tick(AsyncMock())

    assert stages["retention"].call_count == 2
