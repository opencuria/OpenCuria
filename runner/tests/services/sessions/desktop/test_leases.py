"""Durable desktop lease ownership fencing in the store and the manager."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.services.sessions.desktop.lease_store import DesktopLeaseStore, InputClaim
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.mocks import mocked


class DesktopLeaseTests(DesktopLeaseTestCase):
    async def test_input_ownership_serializes_consumers_and_fences_handover(self):
        await self.reserve()
        await self.reserve(lease_id="two", owner_id="second", kind="computeruse")
        with pytest.raises(ValueError, match="live held lease"):
            await self.store.input_ownership(
                InputClaim(str(self.ws), "one", "epoch", 1), acquire=True
            )
        await self.store.activate("one", "epoch", 1)
        await self.store.activate("two", "epoch", 1)

        async def input_owner(lease, acquire=True, epoch="epoch"):
            return await self.store.input_ownership(
                InputClaim(str(self.ws), lease, epoch, 1), acquire=acquire
            )

        assert await input_owner("one") == 1
        with pytest.raises(ValueError, match="busy"):
            await input_owner("two")
        with pytest.raises(ValueError, match="stale"):
            await input_owner("one", epoch="old")
        await input_owner("one", False)
        assert await input_owner("one") == 1
        await input_owner("one", False)
        assert await input_owner("two") == 2
        # A delayed release from the previous owner cannot unlock the new one.
        await input_owner("one", False)
        with pytest.raises(ValueError, match="busy"):
            await input_owner("one")
        await self.store.mark_closing("two")
        await self.store.finish("two")
        assert await input_owner("one") == 3

    async def test_reserve_durable_unactivated_and_tombstone(self):
        row = await self.reserve()
        assert not row["activated"]
        reopened = DesktopLeaseStore(self.directory.name)
        assert await reopened.get("one") == row
        await reopened.mark_closing("one")
        await reopened.finish("one")
        with pytest.raises(ValueError, match="Desktop lease ended or stale epoch"):
            await self.reserve()
        with pytest.raises(ValueError, match="Desktop lease ended"):
            await self.store.renew("one", "epoch", 1, 180)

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

    async def test_epoch_and_identity_fences(self):
        await self.reserve()
        cases: tuple[dict[str, Any], ...] = (
            {"epoch": "other"},
            {"owner_id": "other"},
            {"revision": 2},
            {"workspace_id": "other"},
        )
        for kwargs in cases:
            with pytest.raises(
                ValueError,
                match=r"Desktop lease (cannot advance revision|ended or stale epoch|identity mismatch)",
            ):
                await self.reserve(**kwargs)

    async def test_viewer_revision_cannot_replace_closing(self):
        await self.reserve(kind="viewer")
        await self.store.activate("one", "epoch", 1)
        await self.store.mark_closing("one")
        with pytest.raises(ValueError, match="Desktop lease cannot advance revision"):
            await self.reserve(kind="viewer", revision=2)
        await self.store.finish("one")
        assert (await self.reserve(kind="viewer", revision=2))["revision"] == 2

    async def test_concurrent_reserves_single_identity(self):
        results = await asyncio.gather(*[self.reserve() for _ in range(20)])
        assert all(row == results[0] for row in results)
        assert len(await self.store.list_workspace(str(self.ws))) == 1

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

    async def test_database_file_private(self):
        await self.reserve()
        assert self.store.path.stat().st_mode & 511 == 384
