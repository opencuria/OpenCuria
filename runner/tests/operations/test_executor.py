"""Lifecycle admission and durable publication under delayed or failed storage."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import structlog.testing
from typing_extensions import override

from src.application import RunnerApplication
from src.config import RunnerSettings
from src.operations import executor as executor_module
from src.operations.commands import CommandResult, LifecycleCommands
from src.operations.evidence import WorkspaceEvidence
from src.operations.executor import OperationExecutor
from src.runtime.base import (
    ImageBuild,
    ProgressCallback,
    RuntimeInventory,
    StorageResource,
)
from src.runtime.json_values import JsonObject
from src.service import WorkspaceService
from src.services.operation_journal import Journal
from tests.support.interface import Socket, make_executor
from tests.support.logs import rendered_logs
from tests.support.runtime import FakeRuntime

#: Guest-derived text in a journaled record; no part may reach a log line
#: (pydantic elides the middle of long values, so tests look for a fragment).
LEAKED = "sk-live-SECRET-TOKEN-123"


def command(operation_id: str = "first", target: str = "workspace") -> JsonObject:
    """Return an exact lifecycle identity with independent resource selection."""
    return {
        "task_id": operation_id,
        "operation_id": operation_id,
        "attempt": 1,
        "target": target,
        "runner_id": "runner",
        "workspace_id": target,
    }


def _result(journal: Journal, operation_id: str) -> JsonObject | None:
    """Return the journaled result of an operation that must have a record."""
    record = journal.lookup(operation_id)
    assert record is not None
    return record[2]


class InventoryRuntime(FakeRuntime):
    """Runtime double whose storage inventory is one prepared answer."""

    def __init__(self, inventory: RuntimeInventory) -> None:
        self.prepared = inventory

    @override
    async def inventory(self) -> RuntimeInventory:
        return self.prepared


class StaticCommands:
    """Command port double answering every command with one result."""

    def __init__(self, result: CommandResult | None = None) -> None:
        self.execute = AsyncMock(return_value=result)


@pytest.mark.asyncio
async def test_repeated_cancellation_drains_sqlite_before_releasing_io_queue(
    tmp_path, monkeypatch
):
    journal = Journal(str(tmp_path))
    entered = threading.Event()
    release = threading.Event()
    checkpoint = journal.checkpoint

    def delayed_checkpoint(*args):
        entered.set()
        assert release.wait(5)
        checkpoint(*args)

    monkeypatch.setattr(journal, "checkpoint", delayed_checkpoint)
    writing = asyncio.create_task(
        journal.call(journal.checkpoint, "workspace", {"disk": "one"}, {"clean": True})
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        writing.cancel()
        await asyncio.sleep(0)
        writing.cancel()
        reading = asyncio.create_task(
            journal.call(journal.proof, "workspace", {"disk": "one"})
        )
        await asyncio.sleep(0)
        assert not writing.done()
        assert not reading.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await writing
    assert await reading == {"clean": True}
    journal.close()


@pytest.mark.asyncio
async def test_cancelled_delivery_during_fsync_still_executes_once_and_drains(
    tmp_path, monkeypatch
):
    journal = Journal(str(tmp_path))
    entered = threading.Event()
    release = threading.Event()
    begin = journal.begin
    calls = []

    def delayed_begin(*args):
        entered.set()
        assert release.wait(5)
        return begin(*args)

    async def handler(data):
        calls.append(data)
        return CommandResult("workspace:created", {})

    socket = Socket(handler)
    executor = make_executor(socket, journal)
    monkeypatch.setattr(journal, "begin", delayed_begin)
    delivery = asyncio.create_task(
        socket.handlers["/"]["task:create_workspace"](command())
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        delivery.cancel()
        with pytest.raises(asyncio.CancelledError):
            await delivery
        # Both heartbeat and the event loop remain usable during blocked fsync.
        await executor.heartbeat()
        assert calls == []
    finally:
        release.set()
    await executor.drain()
    assert len(calls) == 1
    assert journal.pending()[0][0] == "workspace:created"
    assert not executor.running
    journal.close()


@pytest.mark.asyncio
async def test_terminal_inspection_keeps_target_fenced_but_allows_other_targets(
    tmp_path,
):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def incarnation(workspace_id):
        if workspace_id == "workspace":
            entered.set()
            await release.wait()
        return {"domain": workspace_id}, "running"

    async def handler(data):
        calls.append(data["operation_id"])
        return CommandResult("workspace:created", {})

    socket = Socket(handler)
    journal = Journal(str(tmp_path))
    executor = make_executor(
        socket,
        journal,
        observer=SimpleNamespace(workspace_incarnation=incarnation),
    )
    wrapped = socket.handlers["/"]["task:create_workspace"]
    first = asyncio.create_task(wrapped(command()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await executor.inspect(command()))["status"] == "running"
        await wrapped(command("conflicting"))
        assert journal.lookup("conflicting") is None
        await wrapped(command("independent", "other-workspace"))
        assert calls == ["first", "independent"]
        assert "first" in executor.running
    finally:
        release.set()
        await first
    assert journal.pending("first")[0][0] == "workspace:created"
    journal.close()


@pytest.mark.asyncio
async def test_recovery_retries_transient_inspection_and_continues_other_records(
    tmp_path, monkeypatch
):
    journal = Journal(str(tmp_path), defer_recovery=True)
    for operation_id in ("first", "second"):
        journal.begin("task:create_workspace", command(operation_id, operation_id))
    socket = Socket(AsyncMock())
    reconciler = AsyncMock(side_effect=[OSError("runtime unavailable"), None, None])
    executor = make_executor(socket, journal, reconciler=reconciler)
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: False)
    await executor.replay()
    assert _result(journal, "first") is None
    second = _result(journal, "second")
    assert second is not None
    assert second["execution_finished"] is True
    assert executor._recovered is False
    await executor.replay()
    first = _result(journal, "first")
    assert first is not None
    assert first["outcome_known"] is False
    assert executor._recovered is True
    assert reconciler.await_count == 3
    journal.close()


@pytest.mark.asyncio
async def test_orphan_helpers_keep_crashed_operations_unfinished_and_target_fenced(
    tmp_path, monkeypatch
):
    journal = Journal(str(tmp_path), defer_recovery=True)
    journal.begin("task:create_workspace", command())
    handler = AsyncMock()
    socket = Socket(handler)
    executor = make_executor(socket, journal)
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: True)
    await executor.replay()
    assert journal.pending() == []
    assert journal.unfinished()
    assert executor._recovered is False
    await socket.handlers["/"]["task:create_workspace"](command("replacement"))
    handler.assert_not_awaited()
    assert journal.lookup("replacement") is None
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: False)
    await executor.replay()
    result = journal.pending()[0][1]
    assert result["execution_finished"] is True
    assert result["outcome_known"] is False
    journal.close()


@pytest.mark.asyncio
async def test_terminal_delivery_does_not_overwrite_lifecycle_checkpoint(tmp_path):
    journal = Journal(str(tmp_path))
    incarnation = {"domain": "workspace"}
    newer_proof = {
        "event": "workspace:credentials_injected",
        "credentials_present": True,
        "initialized": True,
        "state": "running",
    }

    async def handler(data):
        # A later lifecycle effect has already replaced the old operation proof.
        await journal.call(journal.checkpoint, "workspace", incarnation, newer_proof)
        return CommandResult("workspace:created", {"credentials_present": False})

    observer = SimpleNamespace(
        workspace_incarnation=AsyncMock(return_value=(incarnation, "running")),
        lifecycle=SimpleNamespace(checkpoint_hook=AsyncMock()),
    )
    socket = Socket(handler)
    make_executor(socket, journal, observer=observer)
    await socket.handlers["/"]["task:create_workspace"](command())
    assert journal.proof("workspace", incarnation) == newer_proof
    observer.workspace_incarnation.assert_not_awaited()
    journal.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["workspace", "wrong-source"])
async def test_capture_recovery_matches_workspace_target_and_published_image_identity(
    tmp_path, source
):
    runtime = InventoryRuntime(
        RuntimeInventory(
            complete=True,
            resources=[
                StorageResource(
                    resource_id="/managed/captured.qcow2",
                    kind="image",
                    managed=True,
                    state="ready",
                    virtual_bytes=50 * 1024**3,
                    metadata={
                        "operation_id": "capture",
                        "image_instance_id": "captured-image",
                        "instance_id": source,
                        "credential_clean": True,
                        "name": "captured",
                        "created_at": "2026-01-01T00:00:00Z",
                        "size_bytes": 100,
                    },
                )
            ],
        )
    )
    service = WorkspaceService(runtime, RunnerSettings(state_dir=str(tmp_path)))
    identity = {
        **command("capture"),
        "failure_event": "image_instance:failed",
        "image_instance_id": "captured-image",
    }
    evidence = await service.publication_evidence(identity)
    if source == "wrong-source":
        assert evidence is None
    else:
        assert evidence is not None
        event, result = evidence
        assert event == "image_instance:created"
        assert result["image_ref"] == "captured-image"
        assert result["target"] == "workspace"
        assert result["virtual_size_bytes"] == 50 * 1024**3
        assert result["min_disk_size_gb"] == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["restart", "failed_cleanup"])
async def test_orphan_guest_script_keeps_build_unfinished_until_guest_stops(
    tmp_path, monkeypatch, stage
):
    snapshot: JsonObject = {
        "complete": True,
        "runtimes": [
            {
                "resources": [
                    {
                        "kind": "workspace",
                        "state": "running",
                        "metadata": {"workspace_id": "image-build-orphan"},
                    }
                ]
            }
        ],
    }
    observer = SimpleNamespace(inventory_for_runner=AsyncMock(return_value=snapshot))
    journal = Journal(str(tmp_path), defer_recovery=True)
    data = command("build", "image")

    async def failed_build(payload):
        return CommandResult("image:build_failed", {"error": "cleanup failed"})

    socket = Socket(failed_build)
    if stage == "restart":
        journal.begin("task:build_image", data)
    executor = make_executor(socket, journal, observer=observer)
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: False)
    if stage == "failed_cleanup":
        await socket.handlers["/"]["task:build_image"](data)
    await executor.replay()
    assert journal.pending() == []
    assert journal.unfinished()
    assert executor._recovered is False
    assert "build" in executor._unresolved
    snapshot["runtimes"][0]["resources"][0]["state"] = "exited"
    await executor.replay()
    result = journal.pending()[0][1]
    assert result["outcome_known"] is False
    assert result["execution_finished"] is True
    journal.close()


def port_command(**updates):
    return {
        "operation_id": "operation",
        "task_id": "operation",
        "attempt": 1,
        "target": "workspace",
        "runner_id": "runner",
        **updates,
    }


async def test_executor_requires_only_commands_storage_and_publisher(tmp_path):
    """No socket, handler table, or implicit emission capture is required."""
    journal = Journal(str(tmp_path))
    commands = StaticCommands(
        CommandResult("workspace:created", {"credentials_present": False})
    )
    publisher = AsyncMock(side_effect=ConnectionError("offline"))
    executor = OperationExecutor(journal, commands, publisher)
    try:
        await executor.execute("task:create_workspace", port_command())
        assert executor.emit is publisher
        commands.execute.assert_awaited_once_with(
            "task:create_workspace", port_command()
        )
        assert journal.pending()[0][0] == "workspace:created"
        # Replacing an outbound connection does not alter port_command execution.
        emit = AsyncMock()
        executor.emit = emit
        await executor.execute("task:create_workspace", port_command())
        assert commands.execute.await_count == 1
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "operation:result"
        with pytest.raises(ValueError, match="collision"):
            await executor.execute(
                "task:create_workspace", port_command(runner_id="foreign")
            )
        assert commands.execute.await_count == 1
    finally:
        await executor.drain()
        journal.close()


async def test_unrecognized_command_and_missing_identity_have_no_effect(tmp_path):
    journal = Journal(str(tmp_path))
    commands = StaticCommands()
    executor = OperationExecutor(journal, commands, AsyncMock())
    try:
        with pytest.raises(ValueError, match="Unsupported"):
            await executor.execute("task:unknown", port_command())
        assert await executor.execute("task:create_workspace", {}) is None
        commands.execute.assert_not_awaited()
        assert journal.unfinished() == []
    finally:
        journal.close()


async def test_a_failing_handler_is_logged_and_finishes_with_an_unknown_outcome(
    tmp_path,
):
    """PY-runner-2: the failure is logged (warning, exc_info) before it commits."""
    journal = Journal(str(tmp_path))
    commands = StaticCommands(CommandResult("workspace:bogus", {}))
    executor = OperationExecutor(journal, commands, AsyncMock())
    committed: list[list[str]] = []
    finish = journal.finish

    def finish_after_log(*args, **kwargs):
        committed.append([entry["event"] for entry in logs])
        return finish(*args, **kwargs)

    journal.finish = finish_after_log
    try:
        with structlog.testing.capture_logs() as logs:
            await executor.execute("task:create_workspace", port_command())
        [failure] = [e for e in logs if e["event"] == "operation_handler_failed"]
        assert (failure["log_level"], failure["exc_info"]) == ("warning", True)
        assert committed == [["operation_handler_failed"]]
        [(event, result)] = journal.pending()
        assert event == "workspace:error"
        assert (result["diagnostic_code"], result["outcome_known"]) == (
            "handler_failed",
            False,
        )
    finally:
        await executor.drain()
        journal.close()


async def test_command_progress_failure_does_not_abort_image_effect(tmp_path):
    async def build_image(
        build: ImageBuild, progress: ProgressCallback | None
    ) -> dict[str, str | int]:
        assert progress is not None
        await progress("still working")
        return {"image_path": "/images/result.qcow2"}

    service = WorkspaceService(FakeRuntime(), RunnerSettings(state_dir=str(tmp_path)))
    service.images.build_image = AsyncMock(side_effect=build_image)
    journal = Journal(str(tmp_path))
    progress = AsyncMock(side_effect=ConnectionError("offline"))
    commands = LifecycleCommands(service, WorkspaceEvidence(service, journal), progress)
    try:
        outcome = await commands.execute("task:build_image", port_command())
        assert outcome.event == "image:built"
        assert outcome.data["image_path"] == "/images/result.qcow2"
        progress.assert_awaited_once()
        assert journal.pending() == []  # persistence belongs to the executor
    finally:
        journal.close()


async def test_application_wires_evidence_before_transport_and_releases_writer(
    tmp_path,
):
    settings = RunnerSettings(state_dir=str(tmp_path))
    service = WorkspaceService(FakeRuntime(), settings)
    application = RunnerApplication(service, settings)
    transport = application.interface
    original_emit = transport._sio.emit
    assert original_emit.__func__.__module__ == "socketio.async_client"
    commands = application.operations.commands
    assert isinstance(commands, LifecycleCommands)
    assert commands._evidence is application.evidence
    assert application.evidence.journal is application.journal
    assert service.journal is application.journal
    # Commands and lifecycle hooks share the one evidence the application owns.
    for manager in (service.lifecycle, service.images):
        assert manager.checkpoint_hook == application.evidence.checkpoint
        assert manager.scrub_proof_hook == application.evidence.scrub_proof
    # Keep this test about ownership and lifecycle rather than real connections.
    transport.stop = AsyncMock()
    await application.stop()
    transport.stop.assert_awaited_once()
    reopened = Journal(str(tmp_path))
    reopened.close()


async def test_replay_skips_an_off_contract_record_and_delivers_the_rest(tmp_path):
    """An off-contract outcome is logged and kept; it never blocks later records."""
    journal = Journal(str(tmp_path))
    journal.begin("task:create_workspace", command("broken", "first"))
    # The record lacks the identity fields operation:result requires.
    journal.finish("broken", "workspace:created", {"operation_id": "broken"})
    delivered = command("delivered", "second")
    journal.begin("task:create_workspace", delivered)
    journal.finish("delivered", "workspace:created", delivered)
    emit = AsyncMock()
    executor = OperationExecutor(journal, StaticCommands(), emit)
    try:
        with structlog.testing.capture_logs() as logs:
            await executor.replay(recover=False)
        emit.assert_awaited_once_with(
            "operation:result", {"event": "workspace:created", "data": delivered}
        )
        warnings = [entry for entry in logs if entry["log_level"] == "warning"]
        assert [(entry["event"], entry["operation_id"]) for entry in warnings] == [
            ("operation_result_off_contract", "broken")
        ]
        assert sorted(data["operation_id"] for _, data in journal.pending()) == [
            "broken",
            "delivered",
        ]
    finally:
        await executor.drain()
        journal.close()


def test_an_off_contract_record_is_logged_without_its_values():
    with rendered_logs() as output:
        payload = executor_module._result_payload(
            "workspace:created", {"operation_id": "broken", "diff": LEAKED}
        )

    assert payload is None
    text = output.getvalue()
    assert "operation_result_off_contract" in text
    assert "PayloadContractError" in text
    assert "SECRET-TOKEN" not in text
