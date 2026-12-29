"""A fenced write holds the ownership in the transaction of the write."""

from __future__ import annotations

import asyncio

import pytest
from asgiref.sync import sync_to_async
from django.db import transaction

from common.write_fence import (
    WriteFence,
    current_write_fence,
    fenced_write,
    hold_write_fence,
    write_fence,
)


class LostError(Exception):
    """The ownership moved."""


class Fence:
    """An ownership that notes in what it was held."""

    def __init__(self, *, lost: bool = False) -> None:
        self.lost = lost
        self.held_in_transaction: list[bool] = []

    def hold(self) -> None:
        self.held_in_transaction.append(transaction.get_connection().in_atomic_block)
        if self.lost:
            raise LostError


@pytest.mark.django_db(transaction=True)
def test_a_write_holds_the_fence_before_it_begins() -> None:
    fence = Fence()

    @fenced_write()
    def write() -> int:
        assert fence.held_in_transaction == [True]
        return 7

    with write_fence(fence):
        assert write() == 7


@pytest.mark.django_db(transaction=True)
def test_nothing_is_written_once_the_ownership_moved() -> None:
    with (
        write_fence(Fence(lost=True)),
        pytest.raises(LostError),
        fenced_write(),
    ):
        raise AssertionError("must not be entered")


def test_without_a_fence_a_write_is_left_alone() -> None:
    """No transaction, so no database is needed."""
    hold_write_fence()
    with fenced_write():
        assert current_write_fence() is None


def test_a_fence_ends_with_its_block_even_after_a_failure() -> None:
    outer, lost = Fence(), Fence(lost=True)
    with write_fence(outer):
        with pytest.raises(LostError), write_fence(lost):
            hold_write_fence()
        assert current_write_fence() is outer
    assert current_write_fence() is None


async def test_tasks_and_threads_inherit_the_fence_they_started_in() -> None:
    fence = Fence()
    seen: list[WriteFence | None] = []

    async def child() -> None:
        seen.append(current_write_fence())
        seen.append(await sync_to_async(current_write_fence)())

    with write_fence(fence):
        task = asyncio.create_task(child())
        with write_fence(None):
            assert current_write_fence() is None
    await task
    assert seen == [fence, fence]
