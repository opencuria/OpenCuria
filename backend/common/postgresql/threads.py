"""A database thread for work that goes on beside the requests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.db import close_old_connections


@asynccontextmanager
async def database_thread() -> AsyncGenerator[None]:
    """Give the database calls inside a thread of their own.

    Django keeps a connection per thread. The thread ends with this context, but its
    connection would stay open until the garbage collector meets it, minutes later:
    some dozens of short runs would use up all the server allows. So it goes back when
    the work ends, as that of a request does.
    """
    async with ThreadSensitiveContext():
        try:
            yield
        finally:
            await sync_to_async(close_old_connections)()
