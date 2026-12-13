"""Runner cleanup RPCs finish even when their caller is cancelled."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.access.shielding import cleanup_rpc


async def test_an_uncancelled_rpc_returns_its_result():
    async def rpc() -> str:
        await asyncio.sleep(0)
        return "closed"

    assert await cleanup_rpc(rpc()) == "closed"


async def test_a_cancelled_caller_still_waits_for_the_rpc_then_is_cancelled():
    finished = asyncio.Event()
    release = asyncio.Event()

    async def rpc() -> str:
        await release.wait()
        finished.set()
        return "closed"

    caller = asyncio.ensure_future(cleanup_rpc(rpc()))
    await asyncio.sleep(0)
    caller.cancel()
    await asyncio.sleep(0)
    assert not caller.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert finished.is_set()


async def test_rpc_failures_propagate():
    async def rpc() -> str:
        raise ConnectionError("runner gone")

    with pytest.raises(ConnectionError, match="runner gone"):
        await cleanup_rpc(rpc())
