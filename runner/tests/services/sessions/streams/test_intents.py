"""Durable stream intents: reservations, owner tombstones and recovery lists."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import closing
from unittest.mock import patch

import pytest

from src.services.sessions.streams.intents import (
    RecordedEnd,
    StreamIntent,
    StreamIntentStore,
)
from src.services.steady_clock import CLOCK

_DAY = 24 * 60 * 60


def _intent(
    connection_id: str = "c1",
    *,
    workspace_id: str = "w1",
    instance_id: str = "i1",
    lease_id: str = "lease-1",
) -> StreamIntent:
    return {
        "connection_id": connection_id,
        "workspace_id": workspace_id,
        "instance_id": instance_id,
        "lease_id": lease_id,
        "epoch": "epoch-1",
        "control_path": f"/var/lib/opencuria/streams/{connection_id}",
        "state": "starting",
    }


@pytest.fixture
def store(tmp_path) -> StreamIntentStore:
    return StreamIntentStore(tmp_path / "state")


async def test_a_reserved_intent_is_read_back_with_its_guest_token(store) -> None:
    await store.reserve(_intent(), {"pid": "42", "start": "7"})

    row = await store.get("c1")

    assert row == {
        **_intent(),
        "guest_token": '{"pid": "42", "start": "7"}',
        "end": None,
    }
    assert await store.get("missing") is None


async def test_reservations_without_a_token_store_none(store) -> None:
    await store.reserve(_intent(), {})

    row = await store.get("c1")
    assert row is not None
    assert row["guest_token"] is None


async def test_a_connection_id_is_reserved_once(store) -> None:
    await store.reserve(_intent())

    with pytest.raises(sqlite3.IntegrityError):
        await store.reserve(_intent(workspace_id="w2"))


async def test_listing_an_owner_fences_its_new_reservations(store) -> None:
    await store.reserve(_intent("c1"))
    await store.reserve(_intent("c2", lease_id="lease-2"))

    rows = await store.owner_rows("lease-1")

    assert [row["connection_id"] for row in rows] == ["c1"]
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await store.reserve(_intent("c3"))
    await store.reserve(_intent("c4", lease_id="lease-2"))
    assert await store.owner_rows("lease-3") == []


async def test_closed_tombstones_stay_and_never_reopen(store) -> None:
    await store.reserve(_intent())
    await store.set_state("c1", "closing")
    await store.set_state("c1", "closed")
    await store.set_state("c1", "held")

    row = await store.get("c1")
    assert row is not None
    assert row["state"] == "closed"
    assert await store.list_unfinished() == []


async def test_an_end_is_kept_until_the_backend_knows_of_it(store) -> None:
    await store.reserve(_intent("ended"))
    await store.reserve(_intent("running"))
    await store.reserve(_intent("over"))
    await store.set_state("over", "closed")
    await store.record_end("ended", 3, None)
    await store.set_state("ended", "closed")

    rows = {row["connection_id"]: row for row in await store.list_recoverable()}
    assert set(rows) == {"ended", "running"}
    assert rows["ended"]["end"] == RecordedEnd(3, None, undelivered=True)

    await store.end_delivered("ended")
    assert [r["connection_id"] for r in await store.list_recoverable()] == ["running"]
    known = await store.get("ended")
    assert known is not None
    assert known["end"] == RecordedEnd(3, None, undelivered=False)


async def _after(days: float, store: StreamIntentStore, ended: str) -> None:
    """End an owner that many days from now."""
    with patch.object(CLOCK, "now", return_value=CLOCK.now() + days * _DAY):
        await store.owner_rows(ended)


async def test_owners_that_ended_long_ago_are_forgotten_with_their_streams(
    store,
) -> None:
    await store.reserve(_intent("closed"))
    await store.reserve(_intent("untold", lease_id="lease-2"))
    await store.reserve(_intent("open", lease_id="lease-3"))
    for owner in ("lease-1", "lease-2", "lease-3"):
        await store.owner_rows(owner)
    await store.set_state("closed", "closed")
    await store.record_end("untold", 0, None)
    await store.set_state("untold", "closed")

    await _after(29, store, "another")
    assert await store.get("closed") is not None
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await store.reserve(_intent("late"))

    await _after(31, store, "another")
    assert await store.get("closed") is None
    assert await store.get("untold") is not None
    assert await store.get("open") is not None
    with closing(sqlite3.connect(store.path)) as db:
        owners = {row[0] for row in db.execute("SELECT lease_id FROM ended_owners")}
    assert owners == {"lease-2", "lease-3", "another"}


async def test_owners_an_earlier_version_ended_count_from_now(tmp_path) -> None:
    """LEGACY(runner-state-columns): it does not note when."""
    with closing(sqlite3.connect(tmp_path / "stream_intents.sqlite3")) as db, db:
        db.execute("CREATE TABLE ended_owners (lease_id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO ended_owners VALUES ('lease-1')")
    store = StreamIntentStore(tmp_path)

    await store.owner_rows("another")
    await _after(29, store, "another")
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await store.reserve(_intent())

    await _after(31, store, "another")
    await store.reserve(_intent())


async def test_the_file_of_an_earlier_version_is_taken_over(tmp_path) -> None:
    """LEGACY(runner-state-columns): it knows no recorded end."""
    earlier = tmp_path / "stream_intents.sqlite3"
    with closing(sqlite3.connect(earlier)) as db, db:
        db.execute(
            "CREATE TABLE intents (connection_id TEXT PRIMARY KEY, "
            "workspace_id TEXT NOT NULL, instance_id TEXT NOT NULL, "
            "lease_id TEXT NOT NULL, epoch TEXT NOT NULL, "
            "control_path TEXT NOT NULL, state TEXT NOT NULL, guest_token TEXT)"
        )
        db.execute(
            "INSERT INTO intents VALUES ('c1','w1','i1','l1','e1','/p','held',NULL)"
        )

    row = await StreamIntentStore(tmp_path).get("c1")

    assert row is not None
    assert (row["state"], row["end"]) == ("held", None)


async def test_unfinished_intents_filter_by_workspace_and_instance(store) -> None:
    await store.reserve(_intent("a"))
    await store.reserve(_intent("b", instance_id="i2"))
    await store.reserve(_intent("c", workspace_id="w2"))

    def ids(rows) -> set[str]:
        return {row["connection_id"] for row in rows}

    assert ids(await store.list_unfinished()) == {"a", "b", "c"}
    assert ids(await store.list_unfinished("w1")) == {"a", "b"}
    assert ids(await store.list_unfinished("w1", "i2")) == {"b"}
    assert ids(await store.list_unfinished(instance_id="i1")) == {"a", "c"}


async def test_finishing_a_workspace_closes_its_streams_and_ends_their_owners(
    store,
) -> None:
    await store.reserve(_intent("a"))
    await store.reserve(_intent("b", instance_id="i2", lease_id="lease-2"))

    await store.finish_workspace("w1", "i1")

    assert {row["connection_id"] for row in await store.list_unfinished()} == {"b"}
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await store.reserve(_intent("c"))
    await store.reserve(_intent("d", instance_id="i2", lease_id="lease-2"))


async def test_intents_survive_a_restart_in_private_files(tmp_path) -> None:
    await StreamIntentStore(tmp_path / "state").reserve(_intent())

    reopened = StreamIntentStore(tmp_path / "state")

    assert await reopened.get("c1") is not None
    assert stat.S_IMODE((tmp_path / "state").stat().st_mode) == 0o700
    assert stat.S_IMODE(reopened.path.stat().st_mode) == 0o600
