"""What a new runner process takes over from the desktops of the last one."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock

import pytest

from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle, RuntimeStatus
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import ProcessLaunch
from src.services.sessions.desktop import adoption
from src.services.sessions.desktop.lease_store import DesktopLeaseStore
from src.services.sessions.desktop.manager import DesktopManager
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase
from tests.support.guest import current_token
from tests.support.mocks import mocked
from tests.support.streams import ManagedProcessRuntime


class DesktopAdoptionTests(DesktopLeaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = ManagedProcessRuntime()
        self.runtime.get_workspace_status = AsyncMock(
            return_value=RuntimeStatus(instance_id="guest", status="running")
        )

    def restarted(self) -> DesktopManager:
        """Return the desktop manager of a new runner process."""
        manager = DesktopManager(
            get_cached=lambda _: WorkspaceInfo(self.ws, "guest", "running"),
            get_runtime=lambda _: self.runtime,
        )
        manager.configure_leases(
            DesktopLeaseStore(self.directory.name),
            "epoch",
            AsyncMock(return_value=True),
        )
        manager._is_desktop_session_live = AsyncMock(return_value=True)
        manager._stop_desktop_process = AsyncMock(
            side_effect=lambda *a, **kw: manager._desktop_sessions.pop(self.ws, None)
        )
        return manager

    async def held(self, token: dict[str, str] | None = None, **fields: Any) -> None:
        """Leave an activated lease behind, as a killed runner does."""
        values: dict[str, Any] = {"kind": "computeruse", **fields}
        await self.reserve(**values)
        await self.store.bind_boot("one", token or current_token())
        await self.store.activate("one", "epoch", 1)

    async def recording(self, command: list[str] | None) -> ProcessHandle | None:
        """Leave a recording behind; without a command it was never started."""
        control_path = guest_control_path("recording")
        await self.store.reserve_recording(
            {
                "recording_id": "recording",
                "lease_id": "one",
                "workspace_id": str(self.ws),
                "instance_id": "guest",
                "owner_id": "owner",
                "epoch": "epoch",
                "control_path": control_path,
                "path": "/workspace/session.mp4",
                "state": "starting",
                "guest_token": current_token(),
            }
        )
        if command is None:
            return None
        handle = await self.runtime.spawn_process(
            "guest",
            ProcessLaunch(
                command, control_path=control_path, expected_token=current_token()
            ),
        )
        await self.runtime.process_detach(handle)
        return handle

    async def test_a_live_desktop_goes_on_as_the_next_generation(self) -> None:
        await self.held()
        await self.store.record_generation(str(self.ws), 7)
        manager = self.restarted()
        assert manager.get_desktop_generation(self.ws) == 7

        await manager.maintain_workspace(self.ws)

        session = manager.get_desktop_session(self.ws)
        assert session is not None
        # Its last one may already be known as stopped.
        assert (session.generation, session.holder_count) == (8, 1)
        assert session.computeruse_run_ids == {"owner"}
        assert (await self.lease())["state"] == "held"
        await manager.maintain_workspace(self.ws)
        assert manager.get_desktop_session(self.ws) is session
        assert self.restarted().get_desktop_generation(self.ws) == 8

    async def test_a_dead_desktop_keeps_its_lease_without_a_session(self) -> None:
        await self.held()
        manager = self.restarted()
        mocked(manager._is_desktop_session_live).return_value = False

        await manager.maintain_workspace(self.ws)

        assert manager.get_desktop_session(self.ws) is None
        assert (await self.lease())["state"] == "held"

    async def test_nothing_of_another_boot_is_taken_over(self) -> None:
        await self.held({"boot_id": "earlier", "init_starttime": "1"})
        manager = self.restarted()

        await manager.maintain_workspace(self.ws)

        assert (await self.lease())["state"] == "expired"
        assert manager.get_desktop_session(self.ws) is None

    async def test_a_lease_that_names_no_boot_is_closed(self) -> None:
        await self.reserve()
        await self.store.activate("one", "epoch", 1)

        await self.restarted().maintain_workspace(self.ws)

        assert (await self.lease())["state"] == "expired"

    async def test_the_owners_of_a_stopped_guest_are_closed_without_asking_it(
        self,
    ) -> None:
        await self.held()
        mocked(self.runtime.get_workspace_status).return_value = RuntimeStatus(
            instance_id="guest", status="stopped"
        )
        manager = self.restarted()
        with mock.patch.object(self.runtime, "probe_managed_token") as probe:
            await manager.maintain_workspace(self.ws)
        probe.assert_not_called()
        assert (await self.lease())["state"] == "expired"

    async def test_an_unreachable_guest_is_asked_again_and_expires_in_the_end(
        self,
    ) -> None:
        await self.held()
        manager = self.restarted()
        with mock.patch.object(
            self.runtime, "probe_managed_token", side_effect=OSError("no route")
        ):
            await manager.maintain_workspace(self.ws)
            assert (await self.lease())["state"] == "held"
            assert manager.get_desktop_session(self.ws) is None
        await manager.maintain_workspace(self.ws)
        assert manager.get_desktop_session(self.ws) is not None

    async def test_a_guest_that_hangs_does_not_hold_up_the_other_owners(self) -> None:
        await self.held()
        await self.reserve(lease_id="ended", kind="mcp")
        await self.store.mark_closing("ended")
        manager = self.restarted()
        with (
            mock.patch.object(
                self.runtime, "probe_managed_token", side_effect=asyncio.Event().wait
            ),
            mock.patch.object(adoption, "_ADOPTION_TIMEOUT", 0.05),
        ):
            await manager.maintain_workspace(self.ws)
        assert (await self.lease("ended"))["state"] == "expired"
        assert (await self.lease())["state"] == "held"

    async def test_a_running_recording_is_watched_until_it_ends(self) -> None:
        await self.held()
        await self.recording(["sleep", "1"])
        manager = self.restarted()

        await manager.maintain_workspace(self.ws)
        started = await manager.desktop_action(
            self.ws, "record_start", {"run_id": "owner"}
        )

        assert started["path"] == "/workspace/session.mp4"
        waiter = manager._recording_waiters["recording"]
        assert not waiter.done()
        assert await asyncio.wait_for(waiter, 10) == 0
        await manager.maintain_workspace(self.ws)
        assert [r["state"] for r in await self.store.recordings("one")] == ["closed"]
        assert (await self.lease())["state"] == "held"

    async def test_a_recording_goes_on_while_the_runner_restarts(self) -> None:
        await self.held()
        await self.recording(["sleep", "60"])
        first = self.restarted()
        await first.maintain_workspace(self.ws)
        await first.detach()
        assert (await self.store.recordings("one"))[0]["state"] == "starting"

        second = self.restarted()
        await second.maintain_workspace(self.ws)
        assert not second._recording_waiters["recording"].done()
        await second.desktop_action(self.ws, "record_stop", {"run_id": "owner"})
        assert (await self.store.recordings("one"))[0]["state"] == "closed"

    async def test_a_recording_that_never_started_has_ended(self) -> None:
        await self.held()
        await self.recording(None)
        manager = self.restarted()
        # The repeated request may come before the first maintenance.
        with pytest.raises(ValueError, match="Recording attempt ended"):
            await manager.desktop_action(self.ws, "record_start", {"run_id": "owner"})
        await manager.maintain_workspace(self.ws)
        assert (await self.store.recordings("one"))[0]["state"] == "closed"

    async def test_a_hold_names_the_boot_before_it_takes_effect(self) -> None:
        manager = self.restarted()
        manager._verify_binding = AsyncMock()

        async def ensure(*_args: object, **_kwargs: object) -> None:
            row = await self.lease()
            assert row["activated"]
            assert json.loads(row["guest_token"]) == current_token()

        manager._ensure_desktop_process_locked = AsyncMock(side_effect=ensure)
        await manager.desktop_action(self.ws, "hold", self.intent())
        mocked(manager._ensure_desktop_process_locked).assert_awaited_once()
