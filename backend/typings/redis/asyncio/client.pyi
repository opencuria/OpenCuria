"""The asyncio pub/sub client of redis-py, as far as the backend uses it."""

from collections.abc import AsyncIterator, Awaitable
from contextlib import AbstractAsyncContextManager

class PubSub(AbstractAsyncContextManager["PubSub", None]):
    async def subscribe(self, *channels: str) -> None: ...
    # Declared without ``async`` like any awaitable-returning method; the
    # library's ``timeout`` parameter name is part of its API.
    def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0
    ) -> Awaitable[dict[str, object] | None]: ...
    def listen(self) -> AsyncIterator[dict[str, object]]: ...
    async def aclose(self) -> None: ...
