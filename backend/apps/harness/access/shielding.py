"""Finish runner RPCs whose callers are being cancelled."""

from __future__ import annotations

import asyncio
from typing import Any

import anyio


async def cleanup_rpc(awaitable: Any) -> Any:
    """Finish a single RPC despite cancellation; never move SDK teardown tasks."""
    cancelled = False
    with anyio.CancelScope(shield=True):
        task = asyncio.ensure_future(awaitable)
        while True:
            try:
                result = await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.done():
                    raise
                cancelled = True
    if cancelled:
        raise asyncio.CancelledError()
    return result
