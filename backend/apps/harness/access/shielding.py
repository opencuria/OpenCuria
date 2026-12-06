"""Finish runner RPCs whose callers are being cancelled."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import TypeVar

import anyio

_T = TypeVar("_T")


async def cleanup_rpc(awaitable: Awaitable[_T]) -> _T:
    """Finish a single RPC despite cancellation; never move SDK teardown tasks."""
    cancelled = False
    task = asyncio.ensure_future(awaitable)
    with anyio.CancelScope(shield=True):
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.done():
                    raise
                cancelled = True
    if cancelled:
        raise asyncio.CancelledError()
    return task.result()
