"""Durable desktop lease ownership fencing in the desktop manager."""

from unittest.mock import AsyncMock

import pytest

from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.mocks import mocked


class DesktopLeaseTests(DesktopLeaseTestCase):
    async def test_agent_lease_can_reserve_renew_release_without_desktop_stop(self):
        manager = self.manager()
        intent = {
            "lease_id": "agent-owner",
            "kind": "agent",
            "owner_id": "agent-run-1",
            "epoch": "epoch",
            "revision": 1,
        }
        reserved = await manager.desktop_action(self.ws, "reserve", intent)
        assert reserved["lease_state"] == "reserved"
        renewed = await manager.desktop_action(self.ws, "renew", intent)
        assert renewed["lease_state"] == "reserved"
        with pytest.raises(ValueError, match="process ownership only"):
            await manager.desktop_action(self.ws, "hold", intent)
        with pytest.raises(ValueError, match="cannot be activated"):
            await self.store.activate("agent-owner", "epoch", 1)

        result = await manager.desktop_action(self.ws, "release", intent)
        assert result["ok"]
        assert result["lease_state"] == "released"
        assert not result["stopped"]
        mocked(manager._stop_desktop_process).assert_not_awaited()
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()

    async def test_agent_release_does_not_require_live_workspace_lookup(self):
        manager = self.manager()
        intent = {
            "lease_id": "agent-gone",
            "kind": "agent",
            "owner_id": "agent-run",
            "epoch": "epoch",
            "revision": 1,
        }
        await manager.desktop_action(self.ws, "reserve", intent)
        manager._get_cached = lambda _: self.fail("Agent release looked up workspace")
        result = await manager.desktop_action(self.ws, "release", intent)
        assert result["ok"]
        assert result["lease_state"] == "released"
        mocked(manager._stop_desktop_process).assert_not_awaited()

    async def test_mcp_release_preserves_last_desktop_stop(self):
        manager = self.manager()
        intent = {**self.intent(), "lease_id": "mcp-owner"}
        await manager.desktop_action(self.ws, "hold", intent)
        result = await manager.desktop_action(self.ws, "release", intent)
        assert result["ok"]
        mocked(manager._stop_desktop_process).assert_awaited_once()

    async def test_binding_and_reserve_never_start_guest(self):
        manager = self.manager()
        assert (await manager.desktop_action(self.ws, "binding"))["epoch"] == "epoch"
        await manager.desktop_action(self.ws, "reserve", self.intent())
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()

    async def test_failed_close_keeps_protective_membership_then_retry(self):
        close = AsyncMock(side_effect=[False, True])
        manager = self.manager(close)
        await manager.desktop_action(self.ws, "hold", self.intent())
        result = await manager.desktop_action(self.ws, "release", self.intent())
        assert result["lease_state"] == "closing"
        assert (await self.lease("one"))["activated"]
        assert result["holder_count"] == 1
        mocked(manager._stop_desktop_process).assert_not_awaited()
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["state"] == "expired"
        assert not (await self.lease("one"))["activated"]

    async def test_close_hook_outside_lock_and_reserve_release_race(self):
        manager = self.manager()

        async def close(lease_id):
            assert not (await manager._desktop_lock(self.ws)).locked()
            return True

        manager.close_owner_streams = close
        result = await manager.desktop_action(self.ws, "release", self.intent())
        assert result["lease_state"] == "released"
        with pytest.raises(ValueError, match="Desktop lease ended or stale epoch"):
            await manager.desktop_action(self.ws, "hold", self.intent())
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()

    async def test_recovery_old_epoch_never_resumes(self):
        await self.reserve(epoch="old")
        manager = self.manager()
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["state"] == "expired"
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()

    async def test_readiness_failure_retains_cleanup_owner(self):
        manager = self.manager()
        mocked(manager._verify_binding).side_effect = RuntimeError("bad X11")
        with pytest.raises(RuntimeError):
            await manager.desktop_action(self.ws, "hold", self.intent())
        assert (await self.lease("one"))["activated"]
        await manager.desktop_action(self.ws, "release", self.intent())
        assert (await self.lease("one"))["state"] == "released"
