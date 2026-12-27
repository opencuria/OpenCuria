"""Desktop recording leases: durable groups, acknowledgements and tokens."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from src.services.sessions.desktop.recordings import COMPUTER_USE_RECORD_DIR
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.mocks import mocked


class DesktopRecordingLeaseTests(DesktopLeaseTestCase):
    async def test_recording_crash_restart_closes_durable_group_without_handle(self):
        manager, runtime, _intent = await self.recording_manager()
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        row = (await self.store.recordings("one"))[0]
        mocked(runtime.spawn_process).assert_awaited_once()
        assert (
            mocked(runtime.spawn_process).call_args.args[1].control_path
            == row["control_path"]
        )
        assert row["path"] == f"{COMPUTER_USE_RECORD_DIR}/run-1/session.mp4"
        restarted = self.manager()
        restarted.epoch = "restart"
        restarted._get_runtime = lambda _: runtime
        restarted._is_desktop_session_live = AsyncMock(return_value=True)
        assert not restarted._recording_handles
        await restarted.maintain_workspace(self.ws)
        mocked(runtime.close_managed_process).assert_awaited_with(
            "guest", row["control_path"]
        )
        assert (await self.store.recordings("one"))[0]["state"] == "closed"
        assert (await self.lease("one"))["state"] == "expired"
        # Discard original transport just as a process crash would.
        for waiter in manager._recording_waiters.values():
            waiter.cancel()
        await asyncio.gather(
            *manager._recording_waiters.values(), return_exceptions=True
        )

    async def test_record_ack_loss_cleanup_failure_retains_owner(self):
        manager, runtime, intent = await self.recording_manager()
        mocked(runtime.spawn_process).side_effect = RuntimeError("ACK lost after spawn")
        with pytest.raises(RuntimeError):
            await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        mocked(runtime.close_managed_process).return_value = False
        result = await manager.desktop_action(self.ws, "release", intent)
        assert not result["ok"]
        assert result["holder_count"] == 1
        assert (await self.lease("one"))["state"] == "closing"
        mocked(manager._stop_desktop_process).assert_not_awaited()
        mocked(runtime.close_managed_process).return_value = True
        await manager.maintain_workspace(self.ws)
        assert (await self.store.recordings("one"))[0]["state"] == "closed"
        assert (await self.lease("one"))["state"] == "expired"

    async def test_a_guest_that_does_not_answer_keeps_the_recording_open(self):
        manager, runtime, intent = await self.recording_manager()
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        mocked(runtime.close_managed_process).side_effect = ConnectionError("away")
        with pytest.raises(RuntimeError, match="unverified"):
            await manager.desktop_action(self.ws, "record_stop", {"run_id": "run-1"})
        assert (await self.store.recordings("one"))[0]["state"] == "closing"
        # Once the guest proved the end, a connection that is gone does not matter.
        mocked(runtime.close_managed_process).side_effect = None
        mocked(runtime.process_close).side_effect = ConnectionError("cut")
        await manager.desktop_action(self.ws, "record_stop", {"run_id": "run-1"})
        assert (await self.store.recordings("one"))[0]["state"] == "closed"
        assert not manager._recording_handles
        await manager.desktop_action(self.ws, "release", intent)

    async def test_hold_ack_loss_expiry_closes_record_attempt(self):
        manager, runtime, _intent = await self.recording_manager()
        # Client never sees hold/record acknowledgements, but guest effects exist.
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        await self.store._db.call(
            lambda db: db.execute(
                "UPDATE desktop_leases SET expires_at=expires_at-3600 WHERE lease_id='one'"
            )
        )
        await manager.maintain_workspace(self.ws)
        mocked(runtime.close_managed_process).assert_awaited_once()
        assert (await self.lease("one"))["state"] == "expired"

    async def test_record_start_idempotent_and_stop_fences_delayed_launch(self):
        manager, runtime, intent = await self.recording_manager()
        first = await manager.desktop_action(
            self.ws, "record_start", {"run_id": "run-1"}
        )
        second = await manager.desktop_action(
            self.ws, "record_start", {"run_id": "run-1"}
        )
        assert first == second
        mocked(runtime.spawn_process).assert_awaited_once()
        await manager.desktop_action(self.ws, "record_stop", {"run_id": "run-1"})
        with pytest.raises(ValueError, match="Recording attempt ended"):
            await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        await manager.desktop_action(self.ws, "release", intent)
        assert (await self.store.recordings("one"))[0]["state"] == "closed"

    async def test_record_stop_before_delayed_start_is_durable_fence(self):
        manager, runtime, intent = await self.recording_manager()
        await manager.desktop_action(self.ws, "record_stop", {"run_id": "run-1"})
        with pytest.raises(ValueError, match="Recording attempt ended"):
            await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        mocked(runtime.spawn_process).assert_not_awaited()
        await manager.desktop_action(self.ws, "release", intent)

    async def test_periodic_recorder_exit_cleanup_closes_intent(self):
        manager, runtime, intent = await self.recording_manager()
        runtime.process_wait = AsyncMock(return_value=0)
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        await asyncio.sleep(0)
        await manager.maintain_workspace(self.ws)
        assert (await self.store.recordings("one"))[0]["state"] == "closed"
        assert (await self.lease("one"))["state"] == "held"
        await manager.desktop_action(self.ws, "release", intent)

    async def test_recording_token_committed_before_spawn_and_passed_unchanged(self):
        import json

        manager, runtime, intent = await self.recording_manager()
        token = {"boot_id": "immutable-boot", "init_starttime": "987"}
        mocked(runtime.probe_managed_token).return_value = token
        mocked(runtime.probe_managed_token).reset_mock()

        async def spawn(instance_id, launch):
            row = (await self.store.recordings("one"))[0]
            assert json.loads(row["guest_token"]) == token
            assert launch.expected_token == token
            return object()

        mocked(runtime.spawn_process).side_effect = spawn
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        mocked(runtime.probe_managed_token).assert_awaited_once_with("guest")
        await manager.desktop_action(self.ws, "release", intent)

    async def test_delayed_recording_probe_revalidates_ended_owner(self):
        manager, runtime, intent = await self.recording_manager()
        entered, proceed = asyncio.Event(), asyncio.Event()

        async def probe(instance):
            entered.set()
            await proceed.wait()
            return {"boot_id": "boot", "init_starttime": "1"}

        mocked(runtime.probe_managed_token).side_effect = probe
        start = asyncio.create_task(
            manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        )
        await entered.wait()
        # Simulate independently persisted owner closure while probe I/O awaits.
        await self.store.mark_closing("one")
        proceed.set()
        with pytest.raises(ValueError, match="ended during guest token probe"):
            await start
        assert await self.store.recordings("one") == []
        mocked(runtime.spawn_process).assert_not_awaited()
        await manager.desktop_action(self.ws, "release", intent)

    async def test_invalid_recording_token_never_publishes_or_spawns(self):
        manager, runtime, intent = await self.recording_manager()
        mocked(runtime.probe_managed_token).return_value = {"boot_id": "partial"}
        with pytest.raises(ValueError, match="Invalid managed guest token"):
            await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        assert await self.store.recordings("one") == []
        mocked(runtime.spawn_process).assert_not_awaited()
        await manager.desktop_action(self.ws, "release", intent)
