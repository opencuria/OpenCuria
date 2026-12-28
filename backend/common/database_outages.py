"""What happens to calls and requests while the database is away.

A run that ends then has done its work already: only the row that says so is
missing, and without it the chat stays busy until recovery. Such calls outlast
the outage. A request is answered with 503 instead, so that its client tries again.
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

#: What a database call raises while the database is away or its connection broke.
DATABASE_AWAY = (OperationalError, InterfaceError)
#: What a client is told then, with a 503 like that of a gateway without its server,
#: and after how many seconds it may ask again (``Retry-After``).
AWAY_DETAIL = "The database is not available. Try again."
AWAY_RETRY_AFTER = 5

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
        except DATABASE_AWAY:
            if loop.time() >= deadline:
                raise
            log.warning("database_call_repeated")
            await asyncio.sleep(interval)


async def outlast_outage_sync(
    call: Callable[..., _Result], *arguments: object
) -> _Result:
    """Do the same for a blocking *call*, on the thread of the ORM."""
    return await outlast_outage(partial(sync_to_async(call), *arguments))
