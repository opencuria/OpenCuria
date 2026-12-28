"""Tests for the steering channel between the service and a running engine."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from apps.harness.contracts.steering import (
    MAX_PENDING_STEERS,
    MAX_STEER_CHARS,
    NO_ACTIVE_RUN_CODE,
    SteerEntry,
    SteeringChannel,
)
from common.exceptions import ConflictError
from tests.apps.harness.contracts.steering_fixtures import recording_channel


def test_submit_trims_validates_and_orders() -> None:
    channel, _ = recording_channel()
    first = channel.submit("  first  ", user_id=7)
    channel.submit("second")
    assert first.content == "first"
    assert first.user_id == 7
    assert [entry.content for entry in channel.pending()] == ["first", "second"]
    with pytest.raises(ValueError, match="empty"):
        channel.submit("   ")
    with pytest.raises(ValueError, match="exceeds"):
        channel.submit("x" * 120_000)


def test_submit_rejects_when_closed_or_full() -> None:
    channel, _ = recording_channel()
    for index in range(MAX_PENDING_STEERS):
        channel.submit(f"m{index}")
    with pytest.raises(ConflictError) as full:
        channel.submit("one too many")
    assert full.value.code == "steer_queue_full"
    assert len(channel.close()) == MAX_PENDING_STEERS
    with pytest.raises(ConflictError) as closed:
        channel.submit("late")
    assert closed.value.code == NO_ACTIVE_RUN_CODE
    assert channel.closed


def test_withdraw_only_removes_pending_entries() -> None:
    channel, _ = recording_channel()
    entry = channel.submit("oops")
    assert channel.withdraw("unknown") is None
    assert channel.withdraw(entry.id) == entry
    assert channel.withdraw(entry.id) is None
    assert channel.pending() == []


async def test_take_requeues_entries_when_delivery_fails() -> None:
    async def broken(_entries: list[SteerEntry]) -> None:
        raise RuntimeError("db down")

    channel = SteeringChannel(deliver=broken)
    channel.submit("keep me")
    with pytest.raises(RuntimeError):
        await channel.take()
    assert [entry.content for entry in channel.pending()] == ["keep me"]


def test_entry_payload_is_secret_free_and_iso_dated() -> None:
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    entry = SteerEntry(id="s1", content="hi", created_at=created, user_id=9)
    assert entry.to_payload() == {
        "id": "s1",
        "content": "hi",
        "created_at": "2026-01-02T03:04:05+00:00",
        "skill_ids": [],
        "client_message_ids": [],
    }


def test_submit_accepts_exactly_the_character_limit() -> None:
    channel, _ = recording_channel()
    assert len(channel.submit("x" * MAX_STEER_CHARS).content) == MAX_STEER_CHARS
    with pytest.raises(ValueError, match="exceeds"):
        channel.submit("x" * (MAX_STEER_CHARS + 1))


async def test_a_run_takes_only_the_messages_of_its_user() -> None:
    """Whoever may write into a shared chat must not act with another's rights."""
    batches: list[list[str]] = []

    async def deliver(entries: list[SteerEntry]) -> None:
        batches.append([entry.content for entry in entries])

    channel = SteeringChannel(deliver, user_id=7)
    channel.submit("theirs", user_id=8)
    channel.submit("unknown")
    assert channel.due() == []
    assert await channel.take() == []
    waiting = asyncio.create_task(channel.next())
    await asyncio.sleep(0)
    channel.submit("mine", user_id=7)
    entry = await asyncio.wait_for(waiting, timeout=1)
    assert entry is not None
    assert entry.content == "mine"
    channel.submit("mine too", user_id=7)
    assert [taken.content for taken in await channel.take()] == ["mine too"]
    assert batches == [["mine"], ["mine too"]]
    assert [entry.content for entry in channel.close()] == ["theirs", "unknown"]


def test_pending_is_a_snapshot() -> None:
    channel, _ = recording_channel()
    channel.submit("a")
    snapshot = channel.pending()
    snapshot.clear()
    assert len(channel.pending()) == 1


async def test_take_delivers_everything_once_and_nothing_after_the_feed_ends() -> None:
    channel, batches = recording_channel()
    assert await channel.take() == []
    channel.submit("a")
    channel.submit("b")
    assert [entry.content for entry in await channel.take()] == ["a", "b"]
    assert batches == [["a", "b"]]
    assert channel.pending() == []
    channel.submit("late")
    channel.end_feed()
    assert await channel.take() == []
    assert [entry.content for entry in channel.pending()] == ["late"]
    assert not channel.closed


async def test_next_waits_for_an_entry_and_delivers_it_alone() -> None:
    channel, batches = recording_channel()
    waiter = asyncio.create_task(channel.next())
    await asyncio.sleep(0)
    assert not waiter.done()
    channel.submit("first")
    channel.submit("second")
    entry = await asyncio.wait_for(waiter, 1)
    assert entry is not None
    assert entry.content == "first"
    assert batches == [["first"]]
    assert [row.content for row in channel.pending()] == ["second"]


async def test_next_returns_none_once_the_feed_ended() -> None:
    channel, batches = recording_channel()
    waiter = asyncio.create_task(channel.next())
    await asyncio.sleep(0)
    channel.end_feed()
    assert await asyncio.wait_for(waiter, 1) is None
    channel.submit("for the follow-up run")
    assert await channel.next() is None
    assert batches == []
    assert len(channel.pending()) == 1


async def test_next_puts_the_entry_back_when_delivery_fails() -> None:
    async def broken(_entries: list[SteerEntry]) -> None:
        raise RuntimeError("db down")

    channel = SteeringChannel(deliver=broken)
    channel.submit("first")
    channel.submit("second")
    with pytest.raises(RuntimeError):
        await channel.next()
    assert [row.content for row in channel.pending()] == ["first", "second"]


async def test_reserved_steer_cannot_be_withdrawn_and_is_delivered_on_ack() -> None:
    channel, batches = recording_channel()
    entry = channel.submit("hello")
    assert channel.reserve(entry.id) == entry
    assert channel.reserve(entry.id) is None
    with pytest.raises(ConflictError) as in_flight:
        channel.withdraw(entry.id)
    assert in_flight.value.code == "steer_in_flight"
    await channel.acknowledge(entry.id)
    assert batches == [["hello"]]
    assert channel.pending() == []
    assert channel.withdraw(entry.id) is None


def test_reserve_refuses_unknown_closed_or_ended_channels() -> None:
    channel, _ = recording_channel()
    entry = channel.submit("hello")
    assert channel.reserve("unknown") is None
    assert channel.withdraw(entry.id) == entry
    ended, _ = recording_channel()
    queued = ended.submit("x")
    ended.end_feed()
    assert ended.reserve(queued.id) is None
    closed, _ = recording_channel()
    closed.close()
    assert closed.reserve("anything") is None


def test_release_keeps_a_rejected_steer_but_drops_an_uncertain_one() -> None:
    channel, _ = recording_channel()
    rejected = channel.submit("rejected")
    uncertain = channel.submit("uncertain")
    channel.reserve(rejected.id)
    channel.reserve(uncertain.id)
    channel.release(rejected.id)
    channel.release(uncertain.id, uncertain=True)
    assert channel.pending() == [rejected]
    assert channel.withdraw(rejected.id) == rejected


async def test_acknowledge_without_reservation_delivers_nothing() -> None:
    channel, batches = recording_channel()
    entry = channel.submit("hello")
    await channel.acknowledge(entry.id)
    assert batches == []
    assert channel.pending() == [entry]


async def test_acknowledge_after_a_stop_delivers_nothing() -> None:
    channel, batches = recording_channel()
    entry = channel.submit("hello")
    channel.reserve(entry.id)
    assert channel.discard() == []
    await channel.acknowledge(entry.id)
    assert batches == []


def test_discard_returns_only_unreserved_entries_and_clears_reservations() -> None:
    channel, _ = recording_channel()
    reserved = channel.submit("in flight")
    free = channel.submit("free")
    channel.reserve(reserved.id)
    assert channel.discard() == [free]
    assert channel.pending() == []
    assert channel.withdraw(reserved.id) is None


def test_close_ends_the_feed_and_returns_unconsumed_entries() -> None:
    channel, _ = recording_channel()
    entry = channel.submit("left over")
    assert channel.close() == [entry]
    assert channel.closed
    assert channel.pending() == []


async def test_messages_another_worker_accepted_wait_here_as_they_were() -> None:
    old, _ = recording_channel()
    first, second = old.submit("first", user_id=7), old.submit("second")
    channel, delivered = recording_channel()
    channel.restore([first, second])
    channel.submit("third")
    assert channel.pending()[:2] == [first, second]
    assert channel.withdraw(second.id) == second
    taken = await channel.take()
    assert [entry.content for entry in taken] == ["first", "third"]
    assert delivered == [["first", "third"]]
