"""Desktop manager cleanup ordering: removal, stop proofs and maintenance."""

import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import pytest

from src.runtime.base import RuntimeStatus
from src.services.steady_clock import CLOCK
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.mocks import mocked
from tests.support.runtime import runtime_with


class DesktopLeaseCleanupTests(DesktopLeaseTestCase):
    async def test_remove_finalizes_recorders_viewers_before_cache_loss(self):
        manager, runtime, lifecycle, registry, streams = await self.lifecycle_manager()

        async def confirmed(ws, instance):
            assert ws in registry._cache
            mocked(runtime.remove_workspace).assert_awaited_once_with("guest")
            return True

        streams.confirm_workspace_ended.side_effect = confirmed
        await lifecycle.remove_workspace(self.ws)
        assert self.ws not in registry._cache
        assert await self.store.list_unfinished(str(self.ws)) == []
        assert await self.store.unfinished_recordings(str(self.ws)) == []
        assert len(await self.store.list_workspace(str(self.ws))) == 2
        mocked(runtime.close_managed_process).assert_not_awaited()
        assert not manager._recording_waiters
        mocked(runtime.process_detach).assert_awaited_once()

    async def test_same_id_remove_allows_a_new_desktop_lease(self):
        (
            manager,
            _runtime,
            lifecycle,
            registry,
            _streams,
        ) = await self.lifecycle_manager()
        await lifecycle.remove_workspace(self.ws)
        assert await self.store.list_unfinished(str(self.ws)) == []
        from src.models import WorkspaceInfo

        registry._cache[self.ws] = WorkspaceInfo(
            self.ws,
            "guest-2",
            "running",
        )
        result = await manager.desktop_action(
            self.ws,
            "hold",
            {**self.intent(), "lease_id": "after-recreate", "kind": "viewer"},
        )
        assert result["ok"]
        assert result["lease_state"] == "held"
        assert (await self.lease("after-recreate"))["instance_id"] == "guest-2"

    async def test_stop_failed_preclose_final_proof_finishes_owners(self):
        manager, _runtime, lifecycle, registry, streams = await self.lifecycle_manager()
        await lifecycle.stop_workspace(self.ws)
        assert registry._cache[self.ws].status == "exited"
        mocked(manager.release_workspace).assert_awaited_once()
        assert await self.store.list_unfinished(str(self.ws)) == []
        assert await self.store.unfinished_recordings(str(self.ws)) == []
        streams.confirm_workspace_ended.assert_awaited_once_with(self.ws, "guest")

    async def test_remove_failure_retains_registry_and_ownership(self):
        _manager, runtime, lifecycle, registry, streams = await self.lifecycle_manager()
        mocked(runtime.remove_workspace).side_effect = RuntimeError("remove failed")
        with pytest.raises(RuntimeError):
            await lifecycle.remove_workspace(self.ws)
        streams.confirm_workspace_ended.assert_not_awaited()
        assert self.ws in registry._cache
        assert len(await self.store.list_unfinished(str(self.ws))) == 2
        assert await self.store.unfinished_recordings(str(self.ws))

    async def test_workspace_ended_mismatched_evidence_rejected(self):
        from src.services.sessions.desktop.process import WorkspaceEndedEvidence

        (
            manager,
            _runtime,
            _lifecycle,
            _registry,
            _streams,
        ) = await self.lifecycle_manager()
        with pytest.raises(
            ValueError, match="Invalid physical workspace-ended evidence"
        ):
            await manager.workspace_ended(
                self.ws,
                "guest",
                WorkspaceEndedEvidence(self.ws, "wrong", "remove"),
            )
        assert len(await self.store.list_unfinished(str(self.ws))) == 2

    async def test_stop_preclose_errors_do_not_skip_physical_proof(self):
        manager, runtime, lifecycle, _registry, streams = await self.lifecycle_manager()
        streams.close_workspace_streams.side_effect = RuntimeError(
            "streams unreachable"
        )
        mocked(manager.release_workspace).side_effect = RuntimeError(
            "desktop unreachable"
        )
        await lifecycle.stop_workspace(self.ws)
        mocked(runtime.stop_workspace).assert_awaited_once_with("guest")
        assert not await self.store.list_unfinished(str(self.ws))

    async def test_failed_post_remove_confirmation_keeps_lookup(self):
        (
            _manager,
            _runtime,
            lifecycle,
            registry,
            streams,
        ) = await self.lifecycle_manager()
        streams.confirm_workspace_ended.return_value = False
        with pytest.raises(RuntimeError, match="confirmation failed"):
            await lifecycle.remove_workspace(self.ws)
        assert self.ws in registry._cache
        assert await self.store.list_unfinished(str(self.ws))

    async def test_public_maintenance_duplicate_ticks_false_cleanup_no_restart(self):
        manager = self.manager(AsyncMock(return_value=False))
        await manager.desktop_action(self.ws, "hold", self.intent())
        await self.store.mark_closing("one")
        await asyncio.gather(
            manager.maintain_workspace(self.ws), manager.maintain_workspace(self.ws)
        )
        assert (await self.lease("one"))["state"] == "closing"
        mocked(manager._stop_desktop_process).assert_not_awaited()
        assert mocked(manager._ensure_desktop_process_locked).await_count == 1
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["activated"]

    async def test_maintenance_terminal_history_never_probes_guest_or_cache(self):
        await self.reserve()
        await self.store.mark_closing("one")
        await self.store.finish("one")
        assert await self.store.unfinished_workspace_ids() == []
        assert await self.store.list_expired(str(self.ws)) == []
        manager = self.manager()
        manager._get_cached = lambda _: self.fail("Terminal history accessed cache")
        manager._get_runtime = lambda _: self.fail("Terminal history probed guest")
        await manager.maintain_workspace(self.ws)
        mocked(manager._ensure_desktop_process_locked).assert_not_awaited()

    async def test_maintenance_other_owner_progresses_while_first_hangs(self):
        await self.reserve(lease_id="first")
        await self.reserve(lease_id="second")
        await self.store.mark_closing("first")
        await self.store.mark_closing("second")
        blocked = asyncio.Event()
        second_closed = asyncio.Event()

        async def close(lease_id):
            if lease_id == "first":
                await blocked.wait()
            else:
                second_closed.set()
            return True

        manager = self.manager(close)
        tick = asyncio.create_task(manager.maintain_workspace(self.ws))
        await asyncio.wait_for(second_closed.wait(), 1)
        blocked.set()
        await tick
        assert (await self.lease("second"))["state"] == "expired"

    async def closing_attempts(self, close: AsyncMock, ticks: int) -> list[int]:
        """Return after which of the ticks, 15 s apart, the owner was asked to end."""
        manager = self.manager(close)
        begun = CLOCK.now()
        attempts = []
        for tick in range(ticks):
            before = close.await_count
            with patch.object(CLOCK, "now", return_value=begun + 15 * tick):
                await manager.maintain_workspace(self.ws)
            if close.await_count > before:
                attempts.append(tick)
        return attempts

    async def test_an_owner_that_does_not_end_is_asked_ever_less_often(self):
        await self.reserve()
        await self.store.mark_closing("one")
        close = AsyncMock(return_value=False)
        assert await self.closing_attempts(close, 32) == [0, 1, 3, 7, 15, 23, 31]
        assert (await self.lease("one"))["state"] == "closing"

    async def test_an_attempt_that_was_cut_off_counts_as_well(self):
        await self.reserve()
        await self.store.mark_closing("one")
        asked = asyncio.Event()

        async def close(_: str) -> bool:
            asked.set()
            await asyncio.Event().wait()
            return True

        manager = self.manager(close)
        tick = asyncio.create_task(manager.maintain_workspace(self.ws))
        await asyncio.wait_for(asked.wait(), 1)
        tick.cancel()
        await asyncio.gather(tick, return_exceptions=True)
        asked.clear()
        await manager.maintain_workspace(self.ws)
        assert not asked.is_set()

    async def test_who_opens_the_desktop_waits_for_no_pause(self):
        await self.reserve(lease_id="left", kind="agent")
        await self.store.mark_closing("left")
        close = AsyncMock(return_value=False)
        manager = self.manager(close)
        await manager.maintain_workspace(self.ws)
        await manager.maintain_workspace(self.ws)
        assert close.await_count == 1
        await manager.desktop_action(self.ws, "reserve", self.intent())
        await manager.maintain_workspace(self.ws)
        assert close.await_count == 2

    async def test_a_desktop_that_may_still_run_keeps_its_last_owner(self):
        manager = self.manager()
        await manager.desktop_action(self.ws, "hold", self.intent())
        stop = mocked(manager._stop_desktop_process)
        ends, stop.side_effect = stop.side_effect, ConnectionError("away")

        answer = await manager.desktop_action(self.ws, "release", self.intent())
        assert (answer["ok"], answer["process_alive"]) == (False, True)
        assert (await self.lease("one"))["state"] == "closing"

        stop.side_effect = ends
        await manager.maintain_workspace(self.ws)
        assert (await self.lease("one"))["state"] == "expired"

    async def test_an_owner_whose_streams_do_not_answer_ends_with_its_guest(self):
        manager = self.manager(AsyncMock(side_effect=ConnectionError("away")))
        guest = runtime_with(get_workspace_status=AsyncMock())
        manager._get_runtime = lambda _: guest
        await manager.desktop_action(self.ws, "hold", self.intent())
        for status, ended in (("running", False), ("stopped", True)):
            mocked(guest.get_workspace_status).return_value = RuntimeStatus(
                instance_id="guest", status=status
            )
            answer = await manager.desktop_action(self.ws, "release", self.intent())
            assert (answer["ok"], answer["process_alive"]) == (ended, not ended)
        assert (await self.lease("one"))["state"] == "released"

    async def test_scoped_expiry_does_not_clean_other_workspace(self):
        await self.reserve()
        await self.store.mark_closing("one")
        assert await self.store.list_expired(str(uuid.uuid4())) == []
        assert len(await self.store.list_expired(str(self.ws))) == 1
