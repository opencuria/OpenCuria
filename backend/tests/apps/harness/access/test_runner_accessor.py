"""Tests for RunnerWorkspaceAccessor against a fake Socket.IO transport."""

from __future__ import annotations

import asyncio
import base64
import threading
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import structlog.testing
from django.db import OperationalError
from typing_extensions import override

from apps.harness.access import runner_accessor
from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_accessor import (
    RunnerWorkspaceAccessor,
    create_harness_accessor,
    route_harness_result,
)
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import Delta, ProviderAdapter, ProviderTimeoutError
from apps.runners.exceptions import RunnerCallTimeoutError, RunnerOfflineError
from tests.apps.harness.support.fakes import RecordingRunnerService
from tests.apps.harness.support.helpers import poll_until
from tests.apps.harness.support.resuming_runner import fast_reconnects
from tests.apps.harness.support.runner_transport import (
    FakeTransport,
    accessor_over,
    emitted_payload,
)
from tests.support.runner_links import RunnerRow


async def test_exec_wait_result_and_request_id_correlation() -> None:
    """exec_wait emits harness:exec_wait and resolves the correlated reply."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        route_harness_result(
            {
                "request_id": payload["request_id"],
                "workspace_id": "ws-1",
                "exit_code": 0,
                "stdout": "out",
                "stderr": "err",
            }
        )

    transport.auto_reply = auto_reply
    accessor = accessor_over(transport)
    result = await accessor.exec_wait(["echo", "hi"])
    assert result.exit_code == 0
    assert result.stdout == "out"
    assert result.stderr == "err"
    payload = emitted_payload(transport, "harness:exec_wait")
    assert payload["workspace_id"] == "ws-1"
    assert payload["workdir"] == "/workspace"
    assert payload["request_id"]


async def test_runner_error_raises() -> None:
    """Runner-reported errors surface as RunnerAccessorError."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        route_harness_result(
            {
                "request_id": payload["request_id"],
                "workspace_id": "ws-1",
                "error": "boom",
            }
        )

    transport.auto_reply = auto_reply
    accessor = accessor_over(transport)
    with pytest.raises(RunnerAccessorError, match="boom"):
        await accessor.exec_wait(["false"])


async def test_exec_wait_timeout_sends_cancel() -> None:
    """A timed-out request emits harness:cancel for cleanup."""
    transport = FakeTransport()
    accessor = accessor_over(transport, default_timeout=30.0)
    with pytest.raises(TimeoutError, match="timed out"):
        await accessor.exec_wait(["sleep", "5"], timeout=0.02)
    events = [event for event, _ in transport.emitted]
    assert events[0] == "harness:exec_wait"
    assert events[-1] == "harness:cancel"


async def test_read_write_list_roundtrip() -> None:
    """read/write/list use request_id correlation and sandbox paths."""
    transport = FakeTransport()
    accessor = accessor_over(transport)

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        if event == "harness:read_file":
            route_harness_result(
                {
                    "request_id": rid,
                    "workspace_id": "ws-1",
                    "content": base64.b64encode(b"hi").decode(),
                    "size": 2,
                    "truncated": False,
                    "mime_type": "text/plain",
                }
            )
        elif event == "harness:write_file_finish":
            route_harness_result(
                {"request_id": rid, "workspace_id": "ws-1", "ok": True}
            )
        elif event == "harness:list":
            route_harness_result(
                {
                    "request_id": rid,
                    "workspace_id": "ws-1",
                    "entries": [
                        {
                            "name": "a.txt",
                            "path": "/workspace/a.txt",
                            "is_dir": False,
                            "size": 2,
                        }
                    ],
                }
            )

    transport.auto_reply = auto_reply
    content = await accessor.read_file("/workspace/a.txt")
    assert content.content == b"hi"
    assert content.mime == "text/plain"
    await accessor.write_file("/workspace/a.txt", b"hi")
    entries = await accessor.list_dir("/workspace")
    assert entries[0].name == "a.txt"
    assert entries[0].is_dir is False

    external = await accessor.read_file("/etc/passwd")
    assert external.content == b"hi"
    assert transport.emitted[-1][1]["path"] == "/etc/passwd"


async def test_unknown_request_id_returns_false() -> None:
    """Unknown ids (late or another process's replies) are routine: no warning."""
    with structlog.testing.capture_logs() as logs:
        assert route_harness_result({"request_id": "nope"}) is False
    assert [entry["log_level"] for entry in logs] == ["debug"]


async def test_result_delivered_from_worker_thread() -> None:
    """Replies arriving on a worker thread still resolve the waiter."""
    transport = FakeTransport()
    finished = threading.Event()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        def from_thread() -> None:
            route_harness_result(
                {
                    "request_id": payload["request_id"],
                    "workspace_id": "ws-1",
                    "exit_code": 0,
                    "stdout": "from-thread",
                    "stderr": "",
                }
            )
            finished.set()

        threading.Thread(target=from_thread, daemon=True).start()

    transport.auto_reply = auto_reply
    result = await asyncio.wait_for(accessor_over(transport).exec_wait(["echo"]), 2)
    assert result.stdout == "from-thread"
    assert finished.wait(timeout=2)


@pytest.mark.django_db(transaction=True)
async def test_create_harness_accessor_uses_live_runner_sid(harness_workspace) -> None:
    """Emit uses the runner SID from the DB, not a stale captured object."""
    service = RecordingRunnerService()
    accessor = await create_harness_accessor(service, str(harness_workspace.id))
    runner = harness_workspace.runner
    runner.sid = "rotated-sid"
    runner.save(update_fields=["sid"])
    await accessor.list_dir("/workspace")
    assert service.emitted[-1][0] == "rotated-sid"


@pytest.mark.django_db(transaction=True)
async def test_create_harness_accessor_rejects_offline_runner(
    harness_workspace,
) -> None:
    """Factory raises when the owning runner is offline."""
    from apps.runners.enums import RunnerStatus
    from apps.runners.exceptions import RunnerOfflineError

    runner = harness_workspace.runner
    runner.status = RunnerStatus.OFFLINE
    runner.sid = ""
    runner.save(update_fields=["status", "sid"])
    with pytest.raises(RunnerOfflineError):
        await create_harness_accessor(
            RecordingRunnerService(), str(harness_workspace.id)
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fence", ["failed", "capturing_image", "resetting"])
async def test_recovery_accessor_only_releases_lease_across_interaction_fence(
    harness_workspace, fence
) -> None:
    """Cleanup can settle a failed VM without admitting new live interaction."""
    from common.exceptions import ConflictError

    workspace = harness_workspace
    if fence == "failed":
        workspace.status = fence
    else:
        workspace.active_operation = fence
    workspace.save(update_fields=["status", "active_operation"])
    service = RecordingRunnerService()
    with pytest.raises(ConflictError):
        await create_harness_accessor(service, str(workspace.id))
    accessor = await create_harness_accessor(
        service, str(workspace.id), allow_lease_cleanup=True
    )
    await accessor.desktop_action("release", {"lease_id": str(uuid.uuid4())})
    assert service.emitted[-1][1] == "harness:desktop_action"
    assert service.emitted[-1][2]["action"] == "release"
    with pytest.raises(ConflictError):
        await accessor.list_dir("/workspace")
    with pytest.raises(ConflictError):
        await accessor.desktop_action("reserve", {})
    assert len(service.emitted) == 1


@pytest.mark.django_db(transaction=True)
async def test_emit_fails_when_runner_goes_offline_mid_run(harness_workspace) -> None:
    """A later emit surfaces a tool-level accessor error if the runner drops."""
    from apps.runners.enums import RunnerStatus

    service = RecordingRunnerService()
    accessor = await create_harness_accessor(service, str(harness_workspace.id))
    runner = harness_workspace.runner
    runner.status = RunnerStatus.OFFLINE
    runner.sid = ""
    runner.save(update_fields=["status", "sid"])
    with pytest.raises(RunnerAccessorError, match="offline"):
        await accessor.list_dir("/workspace")


@pytest.mark.django_db(transaction=True)
async def test_factory_stream_calls_use_live_runner_and_fence(
    harness_workspace,
) -> None:
    """ACKed stream control re-reads the runner SID and the interaction fence."""
    from apps.runners.models.workspaces import Workspace
    from common.exceptions import ConflictError

    service = RecordingRunnerService()
    accessor = await create_harness_accessor(service, str(harness_workspace.id))
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    runner = harness_workspace.runner
    runner.sid = "rotated-sid"
    runner.save(update_fields=["sid"])
    await stream.send(b"ping\n")
    assert service.called[-1][:2] == ("rotated-sid", "workspace:stream_input")
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    calls = len(service.called)
    with pytest.raises(ConflictError):
        await stream.send(b"ping\n")
    assert len(service.called) == calls


@pytest.mark.django_db(transaction=True)
async def test_factory_desktop_hold_uses_configured_geometry_and_fence(
    harness_workspace,
) -> None:
    """Desktop holds carry the persisted framebuffer size behind the fence."""
    from apps.runners.models.workspaces import Workspace
    from common.exceptions import ConflictError

    Workspace.objects.filter(id=harness_workspace.id).update(
        desktop_width=1600, desktop_height=900
    )
    service = RecordingRunnerService()
    accessor = await create_harness_accessor(service, str(harness_workspace.id))
    await accessor.desktop_action("hold", {"lease_id": "viewer"})
    args = service.emitted[-1][2]["args"]
    assert (args["desktop_width"], args["desktop_height"]) == (1600, 900)
    Workspace.objects.filter(id=harness_workspace.id).update(
        active_operation="capturing_image"
    )
    with pytest.raises(ConflictError):
        await accessor.desktop_action("hold", {"lease_id": "viewer"})
    assert len(service.emitted) == 1


async def test_cancelled_wait_still_emits_cancel() -> None:
    """Cancelling exec_wait emits harness:cancel (abort-safety)."""
    import asyncio as _asyncio

    transport = FakeTransport()
    accessor = accessor_over(transport)

    async def _never_reply(event: str, payload: dict[str, Any]) -> None:
        return None

    transport.auto_reply = _never_reply
    task = _asyncio.create_task(accessor.exec_wait(["sleep", "9"], timeout=30.0))
    await transport.event.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    events = [event for event, _ in transport.emitted]
    assert "harness:cancel" in events


class _Unreliable(RunnerRow):
    """A runner whose requests hang and that confirms cancels only at times."""

    def __init__(self, *failures: Exception) -> None:
        super().__init__()
        self.failures = list(failures)
        self.asked: list[str] = []
        self.ended: list[str] = []
        self.accessor = RunnerWorkspaceAccessor(
            "ws-1",
            emit=self.emit,
            deliver=self.deliver,
            link=self.links.link(self.read()),
        )

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        assert event == "harness:exec_wait"
        self.asked.append(payload["request_id"])

    async def deliver(self, event: str, payload: dict[str, Any]) -> None:
        assert (event, payload["workspace_id"]) == ("harness:cancel", "ws-1")
        if self.failures:
            raise self.failures.pop(0)
        self.ended.append(payload["request_id"])

    async def give_up_a_command(self) -> None:
        with pytest.raises(TimeoutError, match="timed out"):
            await self.accessor.exec_wait(["sleep", "9"], timeout=0.02)


async def test_a_cancel_is_repeated_until_the_runner_confirms_it(monkeypatch) -> None:
    """The connection may be dead, or the runner killed before it could end it."""
    monkeypatch.setattr(runner_accessor, "_CANCEL_RETRY_SECONDS", 0.01)
    runner = _Unreliable(
        RunnerCallTimeoutError("harness:cancel"),
        RunnerOfflineError("runner"),
        OperationalError("The database restarts"),
    )
    await runner.give_up_a_command()
    await poll_until(lambda: not runner.accessor._cancels)
    assert runner.ended == runner.asked


async def test_a_runner_that_does_not_answer_holds_nobody_up(monkeypatch) -> None:
    monkeypatch.setattr(runner_accessor, "_CANCEL_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(runner_accessor, "_CANCEL_RETRY_SECONDS", 60)
    runner = _Unreliable(RunnerCallTimeoutError("harness:cancel"))
    await asyncio.wait_for(runner.give_up_a_command(), 5)
    assert not runner.ended
    # Its next process is told at once.
    runner.connect("process-2")
    await poll_until(lambda: runner.ended == runner.asked)


async def test_a_cancel_ends_with_the_runner(monkeypatch) -> None:
    fast_reconnects(monkeypatch)
    runner = _Unreliable(*[RunnerOfflineError("runner")] * 9)
    runner.disconnect(seconds_ago=3600)
    with structlog.testing.capture_logs() as logs:
        with pytest.raises((RunnerAccessorError, TimeoutError)):
            await runner.accessor.exec_wait(["sleep", "9"], timeout=0.02)
        await poll_until(lambda: not runner.accessor._cancels)
    assert "harness_cancel_failed" in [entry["event"] for entry in logs]
    assert not runner.ended


@pytest.mark.django_db(transaction=True)
async def test_a_cancel_reaches_the_current_session_of_the_runner(
    harness_workspace,
) -> None:
    service = RecordingRunnerService()
    accessor = await create_harness_accessor(service, str(harness_workspace.id))
    await accessor._cancel("request-1")
    notice = {"request_id": "request-1", "workspace_id": str(harness_workspace.id)}
    assert service.delivered == [
        (harness_workspace.runner.sid, "harness:cancel", notice)
    ]


async def test_cancel_during_retry_sleep_propagates() -> None:
    """Cancel during the provider retry sleep is not swallowed as a retry."""
    import asyncio as _asyncio

    from apps.harness.native.runner import HarnessRunner

    calls = {"n": 0}

    class _SlowProvider(ProviderAdapter):
        name = "fake"

        @override
        async def chat_stream(
            self, model, messages, tools, opts=None
        ) -> AsyncIterator[Delta]:
            calls["n"] += 1
            raise ProviderTimeoutError("slow", provider="fake")
            yield Delta()  # pragma: no cover -- makes this an async generator

    from apps.harness.tools import default_tool_registry

    runner = HarnessRunner(
        models=ModelBinding(
            StaticModelResolver(
                _SlowProvider(),
            ).resolve
        ),
        tools=default_tool_registry(),
    )
    task = _asyncio.create_task(
        runner._provider_step_with_transient_retry(
            model="m", messages=[], schemas=[], step=1
        )
    )
    await _asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(_asyncio.CancelledError):
        await task
