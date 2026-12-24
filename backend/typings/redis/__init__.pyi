"""Minimal stubs for redis-py, covering what the backend uses.

redis-py leaves ``**kwargs`` and command results untyped; these stubs declare
only the calls the backend makes, with their real signatures and results.
"""

from typing import Self

from redis.retry import Retry

class Redis:
    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        retry: Retry | None = None,
        socket_connect_timeout: float | None = None,
        socket_timeout: float | None = None,
    ) -> Self: ...
    def publish(self, channel: str, message: str | bytes) -> int: ...
    def close(self) -> None: ...
