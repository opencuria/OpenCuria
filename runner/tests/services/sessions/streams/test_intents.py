"""Durable stream intents: reservations, owner tombstones and recovery lists."""

from __future__ import annotations

import sqlite3
import stat

import pytest

from src.services.sessions.streams.intents import StreamIntent, StreamIntentStore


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

    assert row == {**_intent(), "guest_token": '{"pid": "42", "start": "7"}'}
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
