"""The durable desktop lease ledger: reservations, activation, input and recordings."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from src.services.sessions.desktop.lease_store import (
    DesktopInputBusyError,
    DesktopLeaseStore,
    InputClaim,
    LeaseRow,
)
from src.services.steady_clock import CLOCK
from tests.services.sessions.desktop.lease_fixtures import DesktopLeaseTestCase


class DesktopLeaseStoreTests(DesktopLeaseTestCase):
    def advance(self, seconds: float) -> None:
        """Let the ledger's clock run *seconds* ahead for the rest of the test."""
        now = CLOCK.now() + seconds
        patcher = mock.patch.object(CLOCK, "now", return_value=now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def recording(self, recording_id: str = "rec", **fields: Any) -> LeaseRow:
        row: LeaseRow = {
            "recording_id": recording_id,
            "lease_id": "one",
            "workspace_id": str(self.ws),
            "instance_id": "guest",
            "owner_id": "owner",
            "epoch": "epoch",
            "control_path": f"/workspace/.opencuria/managed-recordings/{recording_id}",
            "path": "/workspace/recordings/session.mp4",
            "state": "starting",
        }
        row.update(fields)
        return row

    def claim(self, lease_id: str = "one", activation: int | None = None) -> InputClaim:
        return InputClaim(str(self.ws), lease_id, "epoch", 1, activation)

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

    async def test_database_file_private(self):
        await self.reserve()
        assert self.store.path.stat().st_mode & 511 == 384

    async def test_activation_revision_survives_ledger_reopen(self):
        await self.reserve(kind="computeruse")
        await self.store.activate("one", "epoch", 1, 1)
        await self.store.activate("one", "epoch", 1, 2, active=False)
        # A crash during stop leaves membership protective and fences old holds.
        reopened = DesktopLeaseStore(self.directory.name)
        assert (await self.lease("one", reopened))["activated"]
        with pytest.raises(ValueError, match="Stale desktop activation"):
            await reopened.activate("one", "epoch", 1, 1)
        await reopened.finish_unhold("one", 2)
        assert not (await self.lease("one", reopened))["activated"]

    async def test_invalid_reservations_never_reach_the_ledger(self):
        cases: tuple[tuple[dict[str, Any], str], ...] = (
            ({"kind": "admin"}, "Invalid desktop lease kind"),
            ({"lease_id": ""}, "identity is required"),
            ({"owner_id": ""}, "identity is required"),
            ({"epoch": ""}, "identity is required"),
            ({"revision": 0}, "positive integer"),
            ({"revision": True}, "positive integer"),
            ({"revision": "1"}, "positive integer"),
            ({"ttl": 0}, "ttl must be positive"),
        )
        for fields, message in cases:
            with pytest.raises(ValueError, match=message):
                await self.reserve(**fields)
        assert await self.store.list_workspace(str(self.ws)) == []

    async def test_a_repeat_returns_the_live_row_until_it_expires(self):
        row = await self.reserve()
        assert await self.reserve() == row
        assert await self.store.list_expired(str(self.ws)) == []
        self.advance(181)
        with pytest.raises(ValueError, match="Desktop lease expired"):
            await self.reserve()
        with pytest.raises(ValueError, match="Desktop lease ended"):
            await self.store.renew("one", "epoch", 1, 180)
        with pytest.raises(ValueError, match="ended or stale"):
            await self.store.activate("one", "epoch", 1)
        assert [r["lease_id"] for r in await self.store.list_expired(str(self.ws))] == [
            "one"
        ]

    async def test_renew_extends_only_the_matching_live_lease(self):
        row = await self.reserve(ttl=10)
        for lease_id, epoch, revision in (
            ("two", "epoch", 1),
            ("one", "old", 1),
            ("one", "epoch", 2),
        ):
            with pytest.raises(ValueError, match="Unknown or stale desktop lease"):
                await self.store.renew(lease_id, epoch, revision, 600)
        renewed = await self.store.renew("one", "epoch", 1, 600)
        assert renewed["expires_at"] > row["expires_at"] + 500
        assert (await self.lease())["expires_at"] > row["expires_at"] + 500
        assert not renewed["activated"]
        assert renewed["state"] == "reserved"

    async def test_a_viewer_moves_to_a_new_instance_only_after_it_ended(self):
        viewer: dict[str, Any] = {"kind": "viewer", "owner_id": "user"}
        await self.reserve(**viewer)
        transition = "instance transition requires ended viewer"
        with pytest.raises(ValueError, match=transition):
            await self.reserve(**viewer, instance_id="new", revision=2)
        await self.store.mark_closing("one")
        await self.store.finish("one")
        with pytest.raises(ValueError, match=transition):
            await self.reserve(**viewer, instance_id="new")
        moved = await self.reserve(**viewer, instance_id="new", revision=2)
        assert (moved["instance_id"], moved["revision"], moved["state"]) == (
            "new",
            2,
            "reserved",
        )

    async def test_other_kinds_never_change_instance(self):
        await self.reserve()
        await self.store.mark_closing("one")
        await self.store.finish("one")
        with pytest.raises(
            ValueError, match="instance transition requires ended viewer"
        ):
            await self.reserve(instance_id="new", revision=2)

    async def test_a_viewer_revision_keeps_protective_membership_of_its_epoch(self):
        await self.reserve(kind="viewer", epoch="old")
        await self.store.activate("one", "old", 1, 1)
        with pytest.raises(ValueError, match="Previous epoch requires cleanup"):
            await self.reserve(kind="viewer", revision=2)
        advanced = await self.reserve(kind="viewer", epoch="old", revision=2)
        assert advanced["activated"]
        assert advanced["state"] == "reserved"
        assert (advanced["activation_revision"], advanced["activation_target"]) == (
            1,
            1,
        )
        with pytest.raises(ValueError, match="Stale desktop lease revision"):
            await self.reserve(kind="viewer", epoch="old", revision=1)

    async def test_activation_needs_the_live_lease_and_a_newer_sequence(self):
        with pytest.raises(ValueError, match="ended or stale"):
            await self.store.activate("one", "epoch", 1)
        await self.reserve(kind="computeruse")
        for epoch, revision in (("old", 1), ("epoch", 2)):
            with pytest.raises(ValueError, match="ended or stale"):
                await self.store.activate("one", epoch, revision)
        for invalid in (0, -1, True):
            with pytest.raises(ValueError, match="Invalid desktop activation revision"):
                await self.store.activate("one", "epoch", 1, invalid)
        row = await self.store.activate("one", "epoch", 1, 2)
        assert (row["state"], row["activated"], row["activation_revision"]) == (
            "held",
            True,
            2,
        )
        assert await self.lease() == row
        with pytest.raises(ValueError, match="Stale desktop activation revision"):
            await self.store.activate("one", "epoch", 1, 1)
        # The same sequence may repeat its direction but never flip it.
        assert (await self.store.activate("one", "epoch", 1, 2))["activated"]
        with pytest.raises(ValueError, match="Stale desktop activation revision"):
            await self.store.activate("one", "epoch", 1, 2, active=False)

    async def test_only_managed_agent_claims_unhold(self):
        await self.reserve(lease_id="tab", kind="viewer", owner_id="user")
        await self.store.activate("tab", "epoch", 1, 1)
        with pytest.raises(ValueError, match="Only managed agent claims"):
            await self.store.activate("tab", "epoch", 1, 2, active=False)
        await self.reserve(kind="computeruse")
        await self.store.activate("one", "epoch", 1)
        with pytest.raises(ValueError, match="Only managed agent claims"):
            await self.store.activate("one", "epoch", 1, active=False)
        assert (await self.lease())["activation_target"] == 1

    async def test_unhold_waits_for_input_and_recordings_to_be_released(self):
        await self.reserve(kind="computeruse")
        await self.store.activate("one", "epoch", 1, 1)
        await self.store.input_ownership(self.claim(activation=1), acquire=True)
        with pytest.raises(ValueError, match="Desktop input is still owned"):
            await self.store.activate("one", "epoch", 1, 2, active=False)
        await self.store.input_ownership(self.claim(activation=1), acquire=False)
        await self.store.reserve_recording(self.recording())
        with pytest.raises(ValueError, match="Desktop recording is still active"):
            await self.store.activate("one", "epoch", 1, 2, active=False)
        await self.store.recording_state("rec", "closed")
        row = await self.store.activate("one", "epoch", 1, 2, active=False)
        # Membership stays protective until the physical stop is confirmed.
        assert (row["activated"], row["activation_target"], row["state"]) == (
            True,
            0,
            "held",
        )
        await self.store.finish_unhold("one", 2)
        stopped = await self.lease()
        assert (stopped["activated"], stopped["state"]) == (False, "reserved")

    async def test_a_delayed_unhold_confirmation_after_a_new_hold_is_superseded(self):
        await self.reserve(kind="mcp")
        await self.store.activate("one", "epoch", 1, 1)
        with pytest.raises(ValueError, match="Desktop unhold was superseded"):
            await self.store.finish_unhold("one", 1)
        await self.store.activate("one", "epoch", 1, 2, active=False)
        await self.store.activate("one", "epoch", 1, 3)
        with pytest.raises(ValueError, match="Desktop unhold was superseded"):
            await self.store.finish_unhold("one", 2)
        assert (await self.lease())["activated"]

    async def test_closing_fences_live_leases_only_and_finish_needs_closing(self):
        with pytest.raises(ValueError, match="Unknown desktop lease"):
            await self.store.mark_closing("one")
        with pytest.raises(ValueError, match="Invalid terminal lease state"):
            await self.store.finish("one", "closing")
        await self.reserve()
        await self.store.activate("one", "epoch", 1)
        await self.store.finish("one")
        assert (await self.lease())["state"] == "held"
        closing = await self.store.mark_closing("one")
        assert (closing["state"], closing["activated"]) == ("closing", True)
        assert [r["lease_id"] for r in await self.store.list_expired(str(self.ws))] == [
            "one"
        ]
        await self.store.finish("one", "expired")
        ended = await self.lease()
        assert (ended["state"], ended["activated"]) == ("expired", False)
        assert (await self.store.mark_closing("one"))["state"] == "expired"
        assert await self.store.list_unfinished(str(self.ws)) == []
        assert await self.store.list_expired(str(self.ws)) == []

    async def test_leases_that_ended_long_ago_are_forgotten_with_their_recordings(
        self,
    ):
        await self.reserve(kind="computeruse")
        await self.store.reserve_recording(self.recording())
        await self.store.recording_state("rec", "closed")
        await self.reserve(lease_id="closing")
        for lease_id in ("one", "closing"):
            await self.store.mark_closing(lease_id)
        await self.store.finish("one")
        begun = CLOCK.now()
        for days, kept in ((29, {"one", "closing"}), (31, {"closing"})):
            other = f"after {days} days"
            later = begun + days * 24 * 60 * 60
            with mock.patch.object(CLOCK, "now", return_value=later):
                await self.reserve(lease_id=other)
                await self.store.mark_closing(other)
                await self.store.finish(other)
            rows = await self.store.list_workspace(str(self.ws))
            assert kept <= {r["lease_id"] for r in rows}
            assert ("one" in kept) is bool(await self.store.recordings("one"))
        assert await self.store.get("one") is None

    async def test_a_lease_with_an_unclosed_recording_cannot_end(self):
        await self.reserve(kind="computeruse")
        await self.store.activate("one", "epoch", 1)
        await self.store.reserve_recording(self.recording())
        await self.store.mark_closing("one")
        with pytest.raises(ValueError, match="Recording closure is unverified"):
            await self.store.finish("one")
        await self.store.recording_state("rec", "closing")
        with pytest.raises(ValueError, match="Recording closure is unverified"):
            await self.store.finish("one")
        await self.store.recording_state("rec", "closed")
        await self.store.finish("one")
        assert (await self.lease())["state"] == "released"

    async def test_recordings_belong_to_one_live_computer_use_owner(self):
        await self.reserve(lease_id="mcp", kind="mcp")
        with pytest.raises(ValueError, match="ended or mismatched"):
            await self.store.reserve_recording(self.recording(lease_id="mcp"))
        await self.reserve(kind="computeruse")
        for field in ("workspace_id", "instance_id", "owner_id", "epoch"):
            with pytest.raises(ValueError, match="ended or mismatched"):
                await self.store.reserve_recording(self.recording(**{field: "other"}))
        token = {"boot_id": "boot-1", "init_starttime": "123"}
        await self.store.reserve_recording(self.recording(guest_token=token))
        with pytest.raises(ValueError, match="already exists for lease"):
            await self.store.reserve_recording(self.recording("second"))
        [stored] = await self.store.recordings("one")
        assert stored["guest_token"] == '{"boot_id": "boot-1", "init_starttime": "123"}'
        assert stored["state"] == "starting"
        await self.store.recording_state("rec", "closed")
        await self.store.reserve_recording(self.recording("second"))
        assert {r["recording_id"] for r in await self.store.recordings("one")} == {
            "rec",
            "second",
        }
        assert (await self.store.recordings("second-lease")) == []

    async def test_a_closed_recording_is_never_resurrected(self):
        await self.reserve(kind="computeruse")
        await self.store.reserve_recording(self.recording())
        with pytest.raises(ValueError, match="Invalid recording state"):
            await self.store.recording_state("rec", "starting")
        await self.store.recording_state("rec", "closed")
        await self.store.recording_state("rec", "closing")
        [stored] = await self.store.recordings("one")
        assert stored["state"] == "closed"
        assert stored["guest_token"] is None
        assert await self.store.unfinished_recordings(str(self.ws)) == []

    async def test_maintenance_targets_skip_terminal_history(self):
        other = "other-workspace"
        await self.reserve(lease_id="ended", workspace_id=other)
        await self.store.mark_closing("ended")
        await self.store.finish("ended")
        assert await self.store.unfinished_workspace_ids() == []
        await self.reserve(kind="computeruse")
        assert await self.store.unfinished_workspace_ids() == [str(self.ws)]
        await self.store.reserve_recording(self.recording())
        await self.store.mark_closing("one")
        assert [
            r["lease_id"] for r in await self.store.list_unfinished(str(self.ws))
        ] == ["one"]
        assert [
            r["recording_id"]
            for r in await self.store.unfinished_recordings(str(self.ws))
        ] == ["rec"]
        assert await self.store.unfinished_recordings(other) == []
        assert await self.store.list_unfinished(other) == []
        assert len(await self.store.list_workspace(other)) == 1

    async def test_input_claims_name_a_known_lease_of_the_workspace(self):
        await self.reserve()
        await self.store.activate("one", "epoch", 1)
        stale = (
            InputClaim(str(self.ws), "missing", "epoch", 1),
            InputClaim("other-workspace", "one", "epoch", 1),
            InputClaim(str(self.ws), "one", "old", 1),
            InputClaim(str(self.ws), "one", "epoch", 2),
        )
        for claim in stale:
            with pytest.raises(
                ValueError, match="Unknown or stale desktop input owner"
            ):
                await self.store.input_ownership(claim, acquire=True)
        for invalid in (-1, True):
            with pytest.raises(ValueError, match="Invalid desktop input activation"):
                await self.store.input_ownership(
                    self.claim(activation=invalid), acquire=True
                )
        # Releasing input nobody owns answers the zero fence and records nothing.
        assert await self.store.input_ownership(self.claim(), acquire=False) == 0
        self.advance(181)
        with pytest.raises(ValueError, match="requires a live held lease"):
            await self.store.input_ownership(self.claim(), acquire=True)

    async def test_input_busy_is_a_distinct_error_and_reacquire_keeps_the_fence(self):
        await self.reserve()
        await self.reserve(lease_id="two", owner_id="second")
        await self.store.activate("one", "epoch", 1)
        await self.store.activate("two", "epoch", 1)
        assert await self.store.input_ownership(self.claim(), acquire=True) == 1
        assert await self.store.input_ownership(self.claim(), acquire=True) == 1
        with pytest.raises(DesktopInputBusyError):
            await self.store.input_ownership(self.claim("two"), acquire=True)
        assert await self.store.input_ownership(self.claim("two"), acquire=False) == 1

    async def test_a_user_viewer_takes_input_over_and_holds_agents_off(self):
        await self.reserve(kind="computeruse")
        await self.reserve(lease_id="user", owner_id="7", kind="viewer")
        await self.reserve(lease_id="other-user", owner_id="8", kind="viewer")
        for lease_id in ("one", "user", "other-user"):
            await self.store.activate(lease_id, "epoch", 1)
        assert await self.store.input_ownership(self.claim(), acquire=True) == 1
        # The user's viewer preempts the agent's in-flight operation.
        assert await self.store.input_ownership(self.claim("user"), acquire=True) == 2
        state = await self.store.input_state(str(self.ws))
        assert (state.owner, state.user_control, state.user_generation) == (
            "user",
            True,
            1,
        )
        with pytest.raises(DesktopInputBusyError) as busy:
            await self.store.input_ownership(self.claim(), acquire=True)
        assert busy.value.user_control
        # Another user never takes control away from the first.
        with pytest.raises(DesktopInputBusyError):
            await self.store.input_ownership(self.claim("other-user"), acquire=True)
        # The preempted agent's late release leaves the user's control alone.
        await self.store.input_ownership(self.claim(), acquire=False)
        assert (await self.store.input_state(str(self.ws))).user_control
        await self.store.input_ownership(self.claim("user"), acquire=False)
        state = await self.store.input_state(str(self.ws))
        assert (state.owner, state.user_control, state.user_generation) == (
            None,
            False,
            1,
        )
        assert await self.store.input_ownership(self.claim(), acquire=True) == 3

    async def test_a_lapsed_user_viewer_no_longer_holds_agents_off(self):
        await self.reserve(lease_id="user", owner_id="7", kind="viewer", ttl=10)
        await self.reserve(ttl=600)
        await self.store.activate("user", "epoch", 1)
        await self.store.activate("one", "epoch", 1)
        await self.store.input_ownership(self.claim("user"), acquire=True)
        self.advance(11)
        assert not (await self.store.input_state(str(self.ws))).user_control
        assert await self.store.input_ownership(self.claim(), acquire=True) == 2

    async def test_ending_the_user_viewer_gives_control_back(self):
        await self.reserve(lease_id="user", owner_id="7", kind="viewer")
        await self.store.activate("user", "epoch", 1)
        await self.store.input_ownership(self.claim("user"), acquire=True)
        await self.store.mark_closing("user")
        await self.store.finish("user")
        state = await self.store.input_state(str(self.ws))
        assert (state.owner, state.user_control) == (None, False)

    async def test_ledgers_of_earlier_versions_gain_the_user_generation(self):
        """LEGACY(runner-state-columns): they lack who took the input over."""
        ledger = Path(self.directory.name) / "earlier" / self.store.path.name
        ledger.parent.mkdir()
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute(
                "CREATE TABLE desktop_input (workspace_id TEXT PRIMARY KEY, "
                "lease_id TEXT, last_lease_id TEXT NOT NULL, fence INTEGER NOT NULL)"
            )
            db.execute(
                "INSERT INTO desktop_input VALUES (?,?,?,?)",
                (str(self.ws), None, "x", 4),
            )
        state = await DesktopLeaseStore(ledger.parent).input_state(str(self.ws))
        assert (state.fence, state.user_generation) == (4, 0)

    async def test_input_after_an_unhold_request_is_stale(self):
        await self.reserve(kind="computeruse")
        await self.store.activate("one", "epoch", 1, 1)
        await self.store.activate("one", "epoch", 1, 2, active=False)
        for activation in (1, 2):
            with pytest.raises(ValueError, match="Stale desktop input activation"):
                await self.store.input_ownership(
                    self.claim(activation=activation), acquire=True
                )

    async def test_the_ledger_directory_is_private(self):
        # A permissive umask, so only the store's own modes can make it private.
        self.addCleanup(os.umask, os.umask(0o022))
        store = DesktopLeaseStore(f"{self.directory.name}/nested/state")
        assert await store.list_workspace(str(self.ws)) == []
        assert store.path.parent.stat().st_mode & 0o777 == 0o700
        assert store.path.stat().st_mode & 0o777 == 0o600
