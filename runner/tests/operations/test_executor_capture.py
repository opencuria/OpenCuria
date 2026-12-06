"""Capture admission is local defense in depth, not backend ownership."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import RunnerSettings
from src.interfaces.desktop_proxy import _NoSession, _Tunnel
from src.models import WorkspaceInfo
from src.operations.executor import COMMANDS
from src.runtime.base import PtyHandle
from src.service import WorkspaceService
from src.services.capture_fence import CaptureFence
from src.services.operation_journal import Journal
from src.services.sessions.terminals import TerminalSession
from tests.support.interface import make_executor, make_interface
from tests.support.runtime import runtime_with


@pytest.fixture
def service():
    runtime = runtime_with(create_image_instance=AsyncMock())
    service = WorkspaceService(runtime, RunnerSettings())
    ws = uuid.uuid4()
    service.registry._cache[ws] = WorkspaceInfo(
        workspace_id=ws,
        instance_id="guest",
        status="exited",
    )
    service.images.scrub_proof_hook = AsyncMock(return_value=True)
    return service, ws, runtime


async def test_capture_drains_admitted_work_before_proof_and_rejects_new_work(service):
    svc, ws, runtime = service
    admitted, release, proof = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def interaction():
        async with svc.capture_fence.interaction(ws):
            admitted.set()
            await release.wait()
            # A nested call from the already-admitted task must not deadlock.
            async with svc.capture_fence.interaction(ws):
                pass

    async def scrub(_):
        proof.set()
        return True

    svc.images.scrub_proof_hook.side_effect = scrub
    user = asyncio.create_task(interaction())
    await admitted.wait()
    capture = asyncio.create_task(
        svc.images.create_image_instance(
            ws,
            "image",
            image_instance_id="captured",
            operation_id="op",
        )
    )
    await asyncio.sleep(0)
    assert not proof.is_set()
    with pytest.raises(RuntimeError, match="capturing image"):
        await svc.files.read_file(ws, "/workspace/test")
    async with svc.capture_fence.interaction(uuid.uuid4()):
        pass
    release.set()
    await asyncio.gather(user, capture)
    runtime.create_image_instance.assert_awaited_once_with(
        "guest",
        "image",
        image_instance_id="captured",
        operation_id="op",
        credential_clean=True,
    )


@pytest.mark.parametrize("failure", [RuntimeError("failed"), asyncio.CancelledError()])
async def test_capture_cleanup_on_runtime_failure_or_cancellation(service, failure):
    svc, ws, runtime = service
    runtime.create_image_instance.side_effect = failure
    with pytest.raises(type(failure)):
        await svc.images.create_image_instance(ws, "image")
    async with svc.capture_fence.interaction(ws):
        pass
    assert ws not in svc.registry._active


async def test_cancel_capture_while_draining_releases_fence():
    fence = CaptureFence()
    ws = uuid.uuid4()
    async with fence.interaction(ws):

        async def capture():
            async with fence.capture(ws):
                await fence.drain(ws)
                pytest.fail("Must drain admission first")

        task = asyncio.create_task(capture())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with fence.interaction(ws):
        pass


async def test_only_scrub_proof_makes_a_capture_clean(service):
    svc, ws, runtime = service
    svc.images.scrub_proof_hook.return_value = False
    await svc.images.create_image_instance(ws, "image")
    assert runtime.create_image_instance.await_args.kwargs["credential_clean"] is False


@pytest.mark.parametrize(
    ("manager", "method", "args"),
    [
        ("files", "read_file", ("/workspace/test",)),
        ("files", "list_files", ("/workspace",)),
        ("files", "find_files", ("query",)),
        ("files", "write_file_content", ("/workspace/test", "data")),
        ("harness", "exec_harness_command", (["echo", "test"],)),
        ("git", "execute_git_operation", ("list_repos",)),
        ("terminal_manager", "start_terminal", ()),
        ("desktop", "release_workspace", ()),
        ("desktop", "read_desktop_clipboard", ()),
        ("desktop", "write_desktop_clipboard", ("text",)),
        ("background", "list_background_processes", ()),
        ("background", "get_background_status", ("process",)),
        ("background", "stop_background_process", ("process",)),
        ("streams", "stream_start_process", ("connection", ["echo", "test"])),
        ("lifecycle", "stop_workspace", ()),
        ("lifecycle", "resume_workspace", ()),
        ("lifecycle", "remove_workspace", ()),
    ],
)
async def test_composed_manager_interactions_are_guarded(
    service, manager, method, args
):
    svc, ws, _ = service
    async with svc.capture_fence.capture(ws):
        with pytest.raises(RuntimeError, match="capturing image"):
            await getattr(getattr(svc, manager), method)(ws, *args)


async def test_session_id_only_writes_use_original_workspace(service):
    svc, ws, runtime = service
    svc.terminal_manager._terminals["terminal"] = TerminalSession(
        handle=PtyHandle("guest", object()), runtime=runtime, workspace_id=ws
    )
    svc.streams._streams["stream"] = SimpleNamespace(workspace_id=ws)
    async with svc.capture_fence.capture(ws):
        for method, args in [
            (svc.terminal_manager.write_terminal, ("terminal", b"text")),
            (svc.terminal_manager.resize_terminal, ("terminal", 80, 24)),
            (svc.streams.stream_write, ("stream", b"text")),
            (svc.streams.stream_write_eof, ("stream",)),
        ]:
            with pytest.raises(RuntimeError, match="capturing image"):
                await method(*args)


async def test_websocket_exec_rejection_keeps_result_envelope(service, tmp_path):
    svc, ws, _ = service
    interface = make_interface(svc, RunnerSettings(state_dir=str(tmp_path)))
    interface._sio.emit = AsyncMock()
    async with svc.capture_fence.capture(ws):
        await interface._sio.handlers["/"]["harness:exec_wait"](
            {
                "workspace_id": str(ws),
                "request_id": "request",
                "command": ["echo", "test"],
            }
        )
        await asyncio.gather(*interface._running_tasks.values())
    emit = interface._sio.emit
    assert isinstance(emit, AsyncMock)
    assert emit.await_args is not None
    event, payload = emit.await_args.args
    assert event == "harness:exec_wait_result"
    assert payload["request_id"] == "request"
    assert "capturing image" in payload["error"]


async def test_desktop_proxy_paths_are_guarded(service, tmp_path):
    svc, ws, _ = service
    interface = make_interface(svc, RunnerSettings(state_dir=str(tmp_path)))
    proxy = interface._desktop_proxy
    reader = asyncio.create_task(asyncio.sleep(0))
    proxy._tunnels["tunnel"] = _Tunnel(_NoSession(), MagicMock(), reader, ws)
    async with svc.capture_fence.capture(ws):
        with pytest.raises(RuntimeError, match="capturing image"):
            await proxy.fetch_http(ws, "/vnc.html")
        with pytest.raises(RuntimeError, match="capturing image"):
            await proxy.open_tunnel(ws, "new")
        with pytest.raises(RuntimeError, match="capturing image"):
            await proxy.send("tunnel")
    await reader


async def test_second_capture_is_rejected_and_does_not_release_first():
    fence = CaptureFence()
    ws = uuid.uuid4()
    async with fence.capture(ws):
        with pytest.raises(RuntimeError, match="capturing image"):
            async with fence.capture(ws):
                pass
        with pytest.raises(RuntimeError, match="capturing image"):
            async with fence.interaction(ws):
                pass


async def test_live_call_queued_behind_stop_is_rejected_after_epoch_change(service):
    svc, ws, _ = service
    async with svc.registry.lifecycle(ws):
        task = asyncio.create_task(svc.files.read_file(ws, "/workspace/test"))
        await asyncio.sleep(0)
        assert not task.done()
        assert not svc.capture_fence._users
    with pytest.raises(RuntimeError, match="lifecycle changed"):
        await asyncio.wait_for(task, 1)


async def test_lifecycle_queued_before_capture_cannot_run_inside_capture(service):
    svc, ws, runtime = service
    runtime.get_workspace_status = AsyncMock()
    async with svc.registry.lifecycle(ws):
        stop = asyncio.create_task(svc.lifecycle.stop_workspace(ws))
        await asyncio.sleep(0)
        capture = asyncio.create_task(svc.images.create_image_instance(ws, "image"))
        await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="capturing image"):
        await asyncio.wait_for(stop, 1)
    await asyncio.wait_for(capture, 1)
    runtime.get_workspace_status.assert_not_awaited()


async def test_stop_closes_active_stream_read_before_capture_drains(service):
    svc, ws, runtime = service
    entered, closed, stopping, release_stop = (asyncio.Event() for _ in range(4))
    svc.registry._cache[ws].status = "running"
    svc.streams._streams["stream"] = SimpleNamespace(
        workspace_id=ws,
        connection_id="stream",
        handle="handle",
        runtime=runtime,
        closed=False,
    )

    async def read(*args):
        entered.set()
        await closed.wait()
        return b""

    async def close(*args, **kwargs):
        closed.set()

    async def remove(*args):
        stopping.set()
        await release_stop.wait()

    runtime.process_read = AsyncMock(side_effect=read)
    runtime.process_close = AsyncMock(side_effect=close)
    runtime.get_workspace_status = AsyncMock(
        return_value=SimpleNamespace(status="running")
    )
    runtime.stop_workspace = AsyncMock()
    svc.credentials.remove_workspace_credentials = AsyncMock(side_effect=remove)
    svc.background.kill_all_background_processes = AsyncMock()
    svc.desktop.release_workspace = AsyncMock()
    svc.streams.confirm_workspace_ended = AsyncMock(return_value=True)
    svc.desktop.workspace_ended = AsyncMock()
    svc.streams.close_workspace_streams = AsyncMock(side_effect=close)
    reader = asyncio.create_task(svc.streams.stream_read_once("stream"))
    await entered.wait()
    stop = asyncio.create_task(svc.lifecycle.stop_workspace(ws))
    await stopping.wait()
    capture = asyncio.create_task(svc.images.create_image_instance(ws, "image"))
    await asyncio.sleep(0)
    release_stop.set()
    await asyncio.wait_for(asyncio.gather(reader, stop, capture), 1)
    assert closed.is_set()
    assert not svc.capture_fence._users
    assert svc.registry._cache[ws].status == "exited"


async def test_admitted_desktop_waiter_is_rechecked_after_stop_epoch(service, tmp_path):
    svc, ws, _ = service
    svc.configure_desktop_leases(str(tmp_path), "epoch")
    lock = await svc.desktop._desktop_lock(ws)
    async with lock:
        task = asyncio.create_task(
            svc.desktop.desktop_action(
                ws,
                "hold",
                {
                    "lease_id": "viewer",
                    "kind": "viewer",
                    "owner_id": "viewer",
                    "revision": 1,
                    "epoch": "epoch",
                },
            )
        )
        await asyncio.sleep(0)
        assert svc.capture_fence._users
        async with svc.registry.lifecycle(ws):
            svc.registry._cache[ws].status = "exited"
    with pytest.raises(RuntimeError, match="lifecycle changed"):
        await asyncio.wait_for(task, 1)


"""Resume failure evidence must never infer stopped/clean from cached state."""


@pytest.fixture
def interface(tmp_path):
    ws = uuid.uuid4()
    incarnation = {"runtime": "qemu", "resource_id": "guest"}
    runtime = runtime_with(
        start_workspace=AsyncMock(),
        validate_reconfigure=AsyncMock(),
        reconfigure_workspace=AsyncMock(),
        workspace_incarnation=AsyncMock(return_value=(incarnation, "running")),
    )
    service = WorkspaceService(runtime, RunnerSettings())
    service.registry._cache[ws] = WorkspaceInfo(
        workspace_id=ws,
        instance_id="guest",
        status="exited",
        credentials_present=False,
    )
    service.credentials.inject_workspace_credentials = AsyncMock(
        side_effect=RuntimeError("inject failed")
    )
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    interface._operations.emit = AsyncMock()
    yield interface, service, runtime, ws, incarnation
    interface._operations.journal.close()


def command(ws):
    return {
        "task_id": str(uuid.uuid4()),
        "operation_id": str(uuid.uuid4()),
        "attempt": 1,
        "target": str(ws),
        "runner_id": str(uuid.uuid4()),
        "workspace_id": str(ws),
        "qemu_vcpus": 2,
        "qemu_memory_mb": 1024,
        "qemu_disk_size_gb": 10,
    }


async def test_started_guest_with_failed_injection_is_unknown(interface):
    iface, service, runtime, ws, incarnation = interface
    iface._operations.journal.checkpoint(
        str(ws),
        incarnation,
        {"state": "exited", "credentials_present": False, "event": "scrubbed"},
    )
    iface._operations.safe_retry = AsyncMock(return_value=False)
    data = command(ws)
    await iface._sio.handlers["/"]["task:resume_workspace"](data)
    result = iface._operations.journal.pending(data["operation_id"])[0][1]
    assert result["observed_status"] == "running"
    assert result["outcome_known"] is False
    assert "credentials_present" not in result
    assert "preserved" in result["error"]
    runtime.start_workspace.assert_awaited_once()
    assert service.registry._cache[ws].credentials_present is None


@pytest.mark.parametrize(
    ("state", "present"), [("running", True), ("exited", False), ("stopped", False)]
)
async def test_known_no_effect_failure_uses_exact_checkpoint(interface, state, present):
    iface, service, runtime, ws, incarnation = interface
    runtime.workspace_incarnation.return_value = (incarnation, state)
    service.lifecycle.resume_workspace = AsyncMock(
        side_effect=RuntimeError("preflight refused")
    )
    iface._operations.safe_retry = AsyncMock(return_value=False)
    iface._operations.journal.checkpoint(
        str(ws),
        incarnation,
        {"state": state, "credentials_present": present, "event": "workspace:resumed"},
    )
    iface._operations.safe_retry = AsyncMock(return_value=False)
    data = command(ws)
    await iface._sio.handlers["/"]["task:resume_workspace"](data)
    result = iface._operations.journal.pending(data["operation_id"])[0][1]
    assert result["observed_status"] == state
    assert result["credentials_present"] is present
    assert result["outcome_known"] is True
    runtime.start_workspace.assert_not_awaited()


@pytest.mark.parametrize(
    "observation",
    [
        None,
        ({"resource_id": "replacement"}, "exited"),
        ({"resource_id": "guest"}, "unknown"),
    ],
)
async def test_missing_or_changed_runtime_proof_cannot_use_cache(
    interface, observation
):
    iface, _service, runtime, ws, incarnation = interface
    iface._operations.journal.checkpoint(
        str(ws),
        incarnation,
        {"state": "exited", "credentials_present": False},
    )
    runtime.workspace_incarnation.return_value = observation
    evidence = await iface._operations.commands._workspace_failure_evidence(ws)
    assert evidence["outcome_known"] is False
    assert "credentials_present" not in evidence


async def test_inspection_failure_is_unknown(interface):
    iface, _service, runtime, ws, _ = interface
    runtime.workspace_incarnation.side_effect = RuntimeError("inspection unavailable")
    assert await iface._operations.commands._workspace_failure_evidence(ws) == {
        "outcome_known": False
    }


async def test_journal_recovery_preserves_explicit_unknown_outcome(tmp_path):
    journal = Journal(str(tmp_path), defer_recovery=True)
    data = command(uuid.uuid4())
    journal.begin("task:resume_workspace", data)
    socket = SimpleNamespace(
        handlers={"/": {event: AsyncMock() for event in COMMANDS}},
        emit=AsyncMock(),
        on=lambda *args: None,
    )
    executor = make_executor(
        socket,
        journal,
        reconciler=AsyncMock(
            return_value=(
                "workspace:error",
                {"outcome_known": False, "error": "uncertain"},
            )
        ),
    )
    await executor.replay()
    result = journal.pending(str(data["operation_id"]))[0][1]
    assert result["outcome_known"] is False
    assert result["execution_finished"] is True
    journal.close()


@pytest.mark.parametrize("old_running_proof", [False, True])
async def test_partial_stop_without_proof_emits_unknown_wrapped_result(
    interface, old_running_proof
):
    iface, service, runtime, ws, incarnation = interface
    if old_running_proof:
        iface._operations.journal.checkpoint(
            str(ws),
            incarnation,
            {"state": "running", "credentials_present": True, "initialized": True},
        )
    runtime.get_workspace_status = AsyncMock(
        return_value=SimpleNamespace(status="running")
    )
    service.credentials.remove_workspace_credentials = AsyncMock(
        side_effect=RuntimeError("partial scrub failed")
    )
    iface._operations.safe_retry = AsyncMock(return_value=False)
    data = command(ws)
    await iface._sio.handlers["/"]["task:stop_workspace"](data)
    result = iface._operations.journal.pending(data["operation_id"])[0][1]
    assert result["observed_status"] == "running"
    assert result["outcome_known"] is False
    assert "credentials_present" not in result
    assert "preserved" in result["error"]
    assert result["execution_finished"] is True
    service.credentials.remove_workspace_credentials.assert_awaited_once()
    assert service.registry._cache[ws].credentials_present is None
    assert iface._operations.emit.call_args.args[1]["data"] == result


@pytest.mark.parametrize(
    ("state", "present"), [("running", True), ("running", False), ("exited", False)]
)
async def test_known_stop_failure_uses_live_checkpoint(interface, state, present):
    iface, service, runtime, ws, incarnation = interface
    runtime.workspace_incarnation.return_value = (incarnation, state)
    service.lifecycle.stop_workspace = AsyncMock(
        side_effect=RuntimeError("stop refused")
    )
    iface._operations.safe_retry = AsyncMock(return_value=False)
    iface._operations.journal.checkpoint(
        str(ws),
        incarnation,
        {"state": state, "credentials_present": present, "event": "scrubbed"},
    )
    data = command(ws)
    await iface._sio.handlers["/"]["task:stop_workspace"](data)
    result = iface._operations.journal.pending(data["operation_id"])[0][1]
    assert result["observed_status"] == state
    assert result["credentials_present"] is present
    assert result["outcome_known"] is True
