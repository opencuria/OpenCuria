"""Harness desktop actions on the runner: results, lease announcements, tunnels."""

from __future__ import annotations

import asyncio
import unittest
import uuid

from tests.support.harness import (
    FakeHarnessService,
    harness_interface,
    harness_payload,
    replace_attribute,
)


class HarnessDesktopActionTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _viewer_lease(workspace_id: uuid.UUID, *, revision: int = 1) -> dict:
        return {
            "lease_id": f"viewer-{workspace_id}",
            "kind": "viewer",
            "owner_id": "viewer-owner",
            "revision": revision,
            "epoch": "fake-desktop-epoch",
        }

    async def test_desktop_action_emits_result(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["harness:desktop_action"]
        await handler(
            harness_payload(
                workspace_id,
                "d1",
                action="binding",
                args={},
            )
        )
        interface._sio.emit.assert_any_await(
            "harness:desktop_action_result",
            {
                "workspace_id": str(workspace_id),
                "request_id": "d1",
                "ok": True,
                "display": ":1",
                "port": 6901,
            },
        )
        assert service.desktop_action_calls == [(workspace_id, "binding", {})]

    async def test_hold_emits_process_before_action_result(self) -> None:
        """Backend must cache proxy state before the child shows a viewer."""
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["harness:desktop_action"]
        await handler(
            harness_payload(
                workspace_id,
                "d-hold",
                action="hold",
                args={"kind": "computeruse", "run_id": "run-1"},
            )
        )
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:process" in events
        assert "harness:desktop_action_result" in events
        assert events.index("desktop:process") < events.index(
            "harness:desktop_action_result"
        )
        process_payload = next(
            call.args[1]
            for call in interface._sio.emit.await_args_list
            if call.args[0] == "desktop:process"
        )
        assert process_payload["guest_ip"] == "172.22.0.2"

    async def test_release_kept_emits_process_release_stopped_closes_tunnels(
        self,
    ) -> None:
        """Kept releases announce process; final releases stop + close tunnels."""
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        from unittest.mock import MagicMock

        kept = MagicMock()
        kept.port = 6901
        kept.generation = 1
        kept.viewer_held = False
        # Another computer-use run keeps the desktop after run-1 releases.
        kept.computeruse_run_ids = {"run-1", "run-2"}
        service.desktop._desktop_sessions[workspace_id] = kept
        handler = interface._sio.handlers["/"]["harness:desktop_action"]
        await handler(
            harness_payload(
                workspace_id,
                "d-kept",
                action="release",
                args={"kind": "computeruse", "run_id": "run-1"},
            )
        )
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:process" in events
        assert "desktop:stopped" not in events

        class StoppingService(FakeHarnessService):
            async def _desktop_action_impl(self, workspace_id, action, args=None):
                self.desktop_action_calls.append((workspace_id, action, args))
                return {
                    "ok": True,
                    "stopped": True,
                    "process_alive": False,
                    "viewer_held": False,
                    "computer_use_active": False,
                    "generation": 0,
                    "epoch": "fake-desktop-epoch",
                }

        service2 = StoppingService()
        interface2 = harness_interface(service2)
        interface2._desktop_proxy._tunnels["t1"] = object()
        closed: list = []

        async def _fake_close(ws_id, **_kwargs):
            closed.append(ws_id)

        replace_attribute(
            self, interface2._desktop_proxy, "close_workspace", _fake_close
        )
        await interface2._sio.handlers["/"]["harness:desktop_action"](
            harness_payload(
                workspace_id,
                "d-stop",
                action="release",
                args={"kind": "computeruse", "run_id": "run-1"},
            )
        )
        events2 = [call.args[0] for call in interface2._sio.emit.await_args_list]
        assert "desktop:stopped" in events2
        # Lifecycle stop is announced before the action result so the
        # backend clears proxy routing before the child tears down its
        # mini viewer.
        assert events2.index("desktop:stopped") < events2.index(
            "harness:desktop_action_result"
        )
        assert closed == [workspace_id]

    async def test_viewer_hold_does_not_close_healthy_tunnels(self) -> None:
        """An idempotent viewer hold keeps concurrent viewers attached."""
        from unittest.mock import MagicMock

        service = FakeHarnessService()
        interface = harness_interface(service)
        interface._desktop_proxy._tunnels["t1"] = object()
        closed: list = []

        async def _fake_close(ws_id, **_kwargs):
            closed.append(ws_id)

        replace_attribute(
            self, interface._desktop_proxy, "close_workspace", _fake_close
        )
        workspace_id = uuid.uuid4()
        session = MagicMock()
        session.port = 6901
        session.viewer_held = True
        session.computeruse_run_ids = set()
        session.generation = 1
        service.desktop._desktop_sessions[workspace_id] = session

        async def _idempotent_viewer_hold(ws_id, action, args=None):
            service.desktop_action_calls.append((ws_id, action, args))
            return {
                "ok": True,
                "port": 6901,
                "viewer": True,
                "computer_use": False,
                "generation": 1,
                "epoch": "fake-desktop-epoch",
            }

        replace_attribute(
            self, service.desktop, "desktop_action", _idempotent_viewer_hold
        )
        # Idempotent hold keeps the same session and does not close tunnels.
        await interface._sio.handlers["/"]["task:start_desktop"](
            {
                "task_id": "task-1",
                "workspace_id": str(workspace_id),
                **self._viewer_lease(workspace_id),
                "desktop_width": 1280,
                "desktop_height": 720,
            }
        )
        assert closed == []
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:started" in events
        assert service.desktop_action_calls == [
            (
                workspace_id,
                "hold",
                {
                    **self._viewer_lease(workspace_id),
                    "desktop_width": 1280,
                    "desktop_height": 720,
                },
            )
        ]

    async def test_viewer_hold_restart_closes_only_target_workspace(
        self,
    ) -> None:
        """Stale restart closes target tunnels before desktop:started."""
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        other_id = uuid.uuid4()
        sentinel = object()
        service.desktop._desktop_sessions[workspace_id] = sentinel
        service.desktop._desktop_sessions[other_id] = object()
        close_order: list = []
        closed: list = []
        orig_emit = interface._sio.emit

        async def _fake_close(ws_id, **_kwargs):
            closed.append(ws_id)
            close_order.append("close")

        replace_attribute(
            self, interface._desktop_proxy, "close_workspace", _fake_close
        )

        async def _spy_emit(event, payload=None, *args, **kwargs):
            if event == "desktop:started":
                close_order.append("started")
            return await orig_emit(event, payload, *args, **kwargs)

        replace_attribute(self, interface._sio, "emit", _spy_emit)

        await interface._sio.handlers["/"]["task:start_desktop"](
            {
                "task_id": "task-2",
                "workspace_id": str(workspace_id),
                **self._viewer_lease(workspace_id),
            }
        )
        assert closed == [workspace_id]
        assert close_order.index("close") < close_order.index("started")
        assert service.desktop._desktop_sessions[workspace_id] is not sentinel

    async def test_stop_desktop_releases_viewer_lease_and_keeps_computer_use(
        self,
    ) -> None:
        """Viewer release with computer-use hold keeps the process cached."""
        from unittest.mock import MagicMock

        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        session = MagicMock()
        session.generation = 2
        session.viewer_held = True
        session.computeruse_run_ids = {"run-1"}
        service.desktop._desktop_sessions[workspace_id] = session
        lease = self._viewer_lease(workspace_id, revision=3)
        await interface._sio.handlers["/"]["task:stop_desktop"](
            {"task_id": "task-2", "workspace_id": str(workspace_id), **lease}
        )
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:viewer_released" in events
        assert "desktop:stopped" not in events
        assert service.desktop_action_calls == [(workspace_id, "release", lease)]

    async def test_task_desktop_rejects_invalid_lease_identity(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        valid = self._viewer_lease(workspace_id)
        invalid = [{}, {**valid, "kind": "computeruse"}, {**valid, "revision": 0}]
        for task in ("start_desktop", "stop_desktop"):
            for lease in invalid:
                with self.subTest(task=task, lease=lease):
                    interface._sio.emit.reset_mock()
                    await interface._sio.handlers["/"][f"task:{task}"](
                        {
                            "task_id": "invalid",
                            "workspace_id": str(workspace_id),
                            **lease,
                        }
                    )
                    assert service.desktop_action_calls == []
                    event, error = interface._sio.emit.await_args.args
                    assert event == "workspace:error"
                    assert error["error"]

    async def test_desktop_record_start_cancelled_by_harness_cancel(self) -> None:
        started = asyncio.Event()

        class BlockingService(FakeHarnessService):
            async def _desktop_action_impl(self, workspace_id, action, args=None):
                self.desktop_action_calls.append((workspace_id, action, args))
                started.set()
                await asyncio.sleep(30)
                return {"ok": True}  # pragma: no cover -- cancelled while sleeping

        service = BlockingService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler_task = asyncio.create_task(
            interface._sio.handlers["/"]["harness:desktop_action"](
                harness_payload(
                    workspace_id,
                    "d-record",
                    action="record_start",
                    args={"run_id": "run-1", "lease_id": "computeruse-lease"},
                )
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        assert "harness:d-record" in interface._running_tasks
        cancel = interface._sio.handlers["/"]["harness:cancel"]
        await cancel({"request_id": "d-record"})
        assert "harness:d-record" not in interface._running_tasks
        await handler_task
        emitted_events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "harness:desktop_action_result" not in emitted_events
