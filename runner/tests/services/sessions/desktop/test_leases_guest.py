"""Desktop leases across guest instances, viewers and input handover."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import structlog.testing

from src.models import DesktopSession
from src.runtime.base import RuntimeStatus
from src.services.sessions.desktop.process import DESKTOP_STOP_COMMAND
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.mocks import mocked
from tests.support.runtime import runtime_with


class DesktopGuestLeaseTests(DesktopLeaseTestCase):
    async def test_stale_epoch_blocks_fresh_reserve_without_guest_effects(self):
        await self.reserve(epoch="old")
        await self.store.activate("one", "old", 1)
        manager = self.manager()
        with pytest.raises(RuntimeError, match="cleanup pending"):
            await manager.desktop_action(
                self.ws, "reserve", {**self.intent(), "lease_id": "new"}
            )
        with pytest.raises(RuntimeError, match="cleanup pending"):
            await manager.desktop_action(
                self.ws, "hold", {**self.intent(), "lease_id": "new"}
            )
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()
        assert await self.store.get("new") is None

    async def test_old_instance_stopped_proof_never_stops_replacement(self):
        await self.reserve(instance_id="old", epoch="old-epoch")
        await self.store.activate("one", "old-epoch", 1)
        manager = self.manager()
        runtime = runtime_with(
            get_workspace_status=AsyncMock(
                return_value=RuntimeStatus(instance_id="old", status="exited")
            )
        )
        manager._get_runtime = lambda _: runtime
        replacement = DesktopSession(self.ws, "guest")
        manager._desktop_sessions[self.ws] = replacement
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["state"] == "expired"
        assert manager._desktop_sessions[self.ws] is replacement
        mocked(manager._stop_desktop_process).assert_not_awaited()

    async def test_old_instance_unknown_status_retains_membership(self):
        await self.reserve(instance_id="old", epoch="old-epoch")
        await self.store.activate("one", "old-epoch", 1)
        manager = self.manager()
        runtime = runtime_with(
            get_workspace_status=AsyncMock(side_effect=RuntimeError("unreachable"))
        )
        manager._get_runtime = lambda _: runtime
        manager._desktop_sessions[self.ws] = DesktopSession(self.ws, "guest")
        with structlog.testing.capture_logs() as logs:
            await manager.maintain_workspace(self.ws)
        # PY-runner-2: an unknown status is logged, never taken as proof.
        assert ("desktop_instance_status_unknown", "debug", True) in [
            (e["event"], e["log_level"], e.get("exc_info")) for e in logs
        ]
        assert (await self.lease("one"))["state"] == "closing"
        assert (await self.lease("one"))["activated"]
        mocked(manager._stop_desktop_process).assert_not_awaited()

    async def test_stopped_guest_closes_recording_without_guest_exec(self):
        manager, runtime, intent = await self.recording_manager()
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        runtime.get_workspace_status = AsyncMock(
            return_value=SimpleNamespace(instance_id="guest", status="stopped")
        )
        mocked(runtime.close_managed_process).side_effect = RuntimeError(
            "no guest exec"
        )
        mocked(manager._is_desktop_session_live).side_effect = RuntimeError(
            "unreachable"
        )
        result = await manager.desktop_action(self.ws, "release", intent)
        assert result["ok"]
        assert (await self.store.recordings("one"))[0]["state"] == "closed"
        mocked(runtime.close_managed_process).assert_not_awaited()
        mocked(manager._stop_desktop_process).assert_not_awaited()

    async def test_terminal_viewer_can_advance_instance_only_at_higher_revision(self):
        await self.reserve(kind="viewer", instance_id="old")
        with pytest.raises(
            ValueError, match="Desktop lease instance transition requires ended viewer"
        ):
            await self.reserve(kind="viewer", instance_id="new", revision=2)
        await self.store.mark_closing("one")
        await self.store.finish("one")
        with pytest.raises(
            ValueError, match="Desktop lease instance transition requires ended viewer"
        ):
            await self.reserve(kind="viewer", instance_id="new")
        row = await self.reserve(kind="viewer", instance_id="new", revision=2)
        assert row["instance_id"] == "new"
        assert not row["activated"]

    async def test_lease_status_never_calls_guest(self):
        manager = self.manager()
        manager._get_runtime = lambda _: self.fail("Read status invoked guest runtime")
        await manager.desktop_action(self.ws, "lease_status", {"lease_id": "unknown"})

    async def test_stopped_status_is_proof_even_when_stream_hook_cannot_exec(self):
        await self.reserve(instance_id="old", epoch="old-epoch")
        await self.store.activate("one", "old-epoch", 1)
        manager = self.manager(AsyncMock(return_value=False))
        removed = runtime_with(
            get_workspace_status=AsyncMock(
                return_value=RuntimeStatus(instance_id="old", status="removed")
            )
        )
        manager._get_runtime = lambda _: removed
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["state"] == "expired"

    async def test_recovery_without_ledger_does_not_touch_unknown_desktop(self):
        manager = self.manager()
        manager._get_runtime = lambda _: self.fail("Unknown desktop must not be killed")
        await manager.maintain_workspace(self.ws)
        mocked(manager._stop_desktop_process).assert_not_awaited()

    async def test_viewer_release_confirms_stop_on_old_guest_and_restarts(self):
        manager, guest, commands = self.guest_manager()
        await manager.desktop_action(self.ws, "hold", self.viewer(1))
        result = await manager.desktop_action(self.ws, "release", self.viewer(1))
        assert result["ok"]
        assert result["lease_state"] == "released"
        assert not guest["xvnc"]
        assert len(commands) == 2
        assert commands[0] == ["bash", "-lc", DESKTOP_STOP_COMMAND]
        assert self.ws not in manager._desktop_sessions
        held = await manager.desktop_action(self.ws, "hold", self.viewer(2))
        assert (held["lease_state"], held["revision"]) == ("held", 2)

    async def test_unconfirmed_stop_keeps_lease_closing_until_xvnc_exits(self):
        manager, guest, _commands = self.guest_manager(stop_kills_xvnc=False)
        await manager.desktop_action(self.ws, "hold", self.viewer(1))
        with structlog.testing.capture_logs() as logs:
            result = await manager.desktop_action(self.ws, "release", self.viewer(1))
        assert not result["ok"]
        assert result["lease_state"] == "closing"
        # PY-runner-2: the failed stop is logged, not swallowed.
        [unverified] = [
            e for e in logs if e["event"] == "desktop_release_stop_unverified"
        ]
        assert (unverified["log_level"], unverified["exc_info"]) == ("warning", True)
        with pytest.raises(ValueError, match="cannot advance revision"):
            await manager.desktop_action(self.ws, "hold", self.viewer(2))
        guest["kills"] = True
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("viewer-tab"))["state"] == "expired"
        held = await manager.desktop_action(self.ws, "hold", self.viewer(2))
        assert held["lease_state"] == "held"

    async def test_unhold_rejects_active_input_and_stale_actions(self):
        manager = self.manager()
        intent = {**self.intent(), "kind": "computeruse", "activation_revision": 1}
        await manager.desktop_action(self.ws, "hold", intent)
        await manager.desktop_action(self.ws, "input_acquire", intent)
        with pytest.raises(ValueError, match="input is still owned"):
            await manager.desktop_action(
                self.ws, "unhold", {**intent, "activation_revision": 2}
            )
        await manager.desktop_action(self.ws, "input_release", intent)
        await manager.desktop_action(
            self.ws, "unhold", {**intent, "activation_revision": 2}
        )
        assert not (await self.lease("one"))["activated"]
        with pytest.raises(ValueError, match="Stale desktop activation"):
            await manager.desktop_action(self.ws, "hold", intent)
        with pytest.raises(ValueError, match="Stale desktop activation"):
            await manager.desktop_action(
                self.ws, "hold", {**intent, "activation_revision": 2}
            )
        await manager.desktop_action(
            self.ws, "hold", {**intent, "activation_revision": 3}
        )
        with pytest.raises(ValueError, match="Stale desktop activation"):
            await manager.desktop_action(
                self.ws, "unhold", {**intent, "activation_revision": 2}
            )
        assert (await self.lease("one"))["activated"]

    async def test_unhold_rejects_mismatched_identity_and_workspace(self):
        manager = self.manager()
        intent = {**self.intent(), "kind": "computeruse", "activation_revision": 1}
        await manager.desktop_action(self.ws, "hold", intent)
        for extra in ({"owner_id": "other"}, {"epoch": "old"}, {"kind": "viewer"}):
            with pytest.raises(
                ValueError, match=r"Desktop lease identity mismatch|Stale runner epoch"
            ):
                await manager.desktop_action(
                    self.ws, "unhold", {**intent, **extra, "activation_revision": 2}
                )
        with pytest.raises(ValueError, match="workspace mismatch"):
            await manager.desktop_action(
                uuid.uuid4(), "unhold", {**intent, "activation_revision": 2}
            )
        assert (await self.lease("one"))["activated"]

    async def test_delayed_input_from_same_agent_cannot_unlock_new_operation(self):
        manager = self.manager()
        intent = {**self.intent(), "kind": "computeruse", "activation_revision": 1}
        await manager.desktop_action(self.ws, "hold", intent)
        await manager.desktop_action(self.ws, "input_acquire", intent)
        await manager.desktop_action(self.ws, "input_release", intent)
        newer = {**intent, "activation_revision": 2}
        await manager.desktop_action(self.ws, "hold", newer)
        await manager.desktop_action(self.ws, "input_acquire", newer)
        await manager.desktop_action(self.ws, "input_release", intent)
        with pytest.raises(ValueError, match="Stale desktop input"):
            await manager.desktop_action(self.ws, "input_acquire", intent)
        other = {**self.intent(), "lease_id": "other", "owner_id": "other-agent"}
        await manager.desktop_action(self.ws, "hold", other)
        assert await manager.desktop_action(self.ws, "input_acquire", other) == {
            "ok": False,
            "busy": True,
            "user_control": False,
        }
        await manager.desktop_action(self.ws, "input_release", newer)
        assert (await manager.desktop_action(self.ws, "input_acquire", other))["ok"]

    async def test_a_user_viewer_takes_control_and_agents_learn_of_it(self):
        manager = self.manager()
        agent = {**self.intent(), "kind": "computeruse", "activation_revision": 1}
        viewer = {**self.intent(), "lease_id": "viewer", "kind": "viewer"}
        await manager.desktop_action(self.ws, "hold", agent)
        await manager.desktop_action(self.ws, "hold", {**viewer, "owner_id": "7"})
        acquired = await manager.desktop_action(self.ws, "input_acquire", agent)
        assert (acquired["user_generation"], acquired["owned"]) == (0, False)
        taken = await manager.desktop_action(self.ws, "input_acquire", viewer)
        assert taken["ok"]
        assert taken["user_generation"] == 1
        assert await manager.desktop_action(self.ws, "input_status") == {
            "ok": True,
            "user_control": True,
            "user_generation": 1,
            "input_owner": "viewer",
        }
        # The agent's in-flight operation learns it no longer owned the input.
        released = await manager.desktop_action(self.ws, "input_release", agent)
        assert released["owned"] is False
        newer = {**agent, "activation_revision": 2}
        await manager.desktop_action(self.ws, "hold", newer)
        assert await manager.desktop_action(self.ws, "input_acquire", newer) == {
            "ok": False,
            "busy": True,
            "user_control": True,
        }
        given_back = await manager.desktop_action(self.ws, "input_release", viewer)
        assert given_back["owned"] is True
        status = await manager.desktop_action(self.ws, "input_status")
        assert (status["user_control"], status["user_generation"]) == (False, 1)

    async def test_input_release_fences_delayed_reacquire_and_release_before_acquire(
        self,
    ):
        manager = self.manager()
        intent = {**self.intent(), "kind": "computeruse", "activation_revision": 1}
        await manager.desktop_action(self.ws, "hold", intent)
        await manager.desktop_action(self.ws, "input_release", intent)
        with pytest.raises(ValueError, match="Stale desktop input"):
            await manager.desktop_action(self.ws, "input_acquire", intent)
        newer = {**intent, "activation_revision": 2}
        await manager.desktop_action(self.ws, "hold", newer)
        await manager.desktop_action(self.ws, "input_acquire", newer)
        await manager.desktop_action(self.ws, "input_release", newer)
        with pytest.raises(ValueError, match="Stale desktop input"):
            await manager.desktop_action(self.ws, "input_acquire", newer)
