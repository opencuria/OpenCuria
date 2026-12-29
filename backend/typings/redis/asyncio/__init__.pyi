"""The asyncio client of redis-py, as far as the backend uses it."""

from collections.abc import Mapping
from types import TracebackType
from typing import Self

from redis.asyncio.client import PubSub

class Redis:
    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        decode_responses: bool = False,
        socket_connect_timeout: float | None = None,
        socket_timeout: float | None = None,
        socket_keepalive: bool | None = None,
        socket_keepalive_options: Mapping[int, int | bytes] | None = None,
    ) -> Self: ...
    async def ping(self) -> bool: ...
    async def publish(self, channel: str, message: str | bytes) -> int: ...
    async def keys(self, pattern: str = "*") -> list[bytes] | list[str]: ...
    def pubsub(self) -> PubSub: ...
    async def aclose(self, close_connection_pool: bool | None = None) -> None: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...
