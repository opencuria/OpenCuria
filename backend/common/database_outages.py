"""Database calls that must not fail because the database restarts.

A run that ends while the database is away has done its work already: only the
row that says so is missing. Without it the chat stays busy until recovery.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TypeVar

import structlog
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError

log = structlog.get_logger(__name__)

#: A database that is away for longer leaves the work to recovery.
OUTAGE_SECONDS = 60.0
RETRY_SECONDS = 1.0

_Result = TypeVar("_Result")


async def outlast_outage(
    call: Callable[[], Awaitable[_Result]],
    *,
    seconds: float = OUTAGE_SECONDS,
    interval: float = RETRY_SECONDS,
) -> _Result:
    """Repeat *call* until the database answers; it must be safe to repeat.

    Raises:
        OperationalError: When the database stayed away for *seconds*.
        InterfaceError: Likewise.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        try:
            return await call()
        except (OperationalError, InterfaceError):
            if loop.time() >= deadline:
                raise
            log.warning("database_call_repeated")
            await asyncio.sleep(interval)


async def outlast_outage_sync(
    call: Callable[..., _Result], *arguments: object
) -> _Result:
    """Do the same for a blocking *call*, on the thread of the ORM."""
    return await outlast_outage(partial(sync_to_async(call), *arguments))
