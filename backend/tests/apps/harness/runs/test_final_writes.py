"""Tests for writes whose outcome a stop must not hide."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.runs.final_writes import commit_durably
from tests.apps.harness.support.commits import CommitBarrier


async def test_commit_fence_preserves_write_failure_as_cancellation_cause():
    barrier = CommitBarrier()
    captured = Mock()

    def write():
        barrier.wait_after_commit()
        raise ValueError("transaction failed")

    caller = asyncio.create_task(commit_durably(sync_to_async(write)(), captured))
    try:
        assert await asyncio.to_thread(barrier.committed.wait, 5)
        caller.cancel()
        barrier.release.set()
        with pytest.raises(asyncio.CancelledError) as stopped:
            await caller
        assert isinstance(stopped.value.__cause__, ValueError)
        assert str(stopped.value.__cause__) == "transaction failed"
        captured.assert_not_called()
    finally:
        barrier.release.set()
        await asyncio.gather(caller, return_exceptions=True)


async def test_commit_fence_rethrows_underlying_error_without_caller_cancellation():
    failure = ValueError("write failed")
    with pytest.raises(ValueError, match="write failed"):
        await commit_durably(AsyncMock(side_effect=failure)(), Mock())


async def test_commit_fence_survives_repeated_cancellation_before_capture():
    barrier = CommitBarrier()
    captured = []

    def write():
        barrier.wait_after_commit()
        return "committed-row"

    caller = asyncio.create_task(
        commit_durably(sync_to_async(write)(), captured.append)
    )
    try:
        assert await asyncio.to_thread(barrier.committed.wait, 5)
        caller.cancel()
        await asyncio.sleep(0)
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        barrier.release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert captured == ["committed-row"]
    finally:
        barrier.release.set()
        await asyncio.gather(caller, return_exceptions=True)
