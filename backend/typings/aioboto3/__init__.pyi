"""Minimal stubs for aioboto3, covering what the Bedrock adapter uses."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

class _EventHooks:
    def register_first(self, event_name: str, handler: Callable[..., None]) -> None: ...

class _ClientMeta:
    events: _EventHooks

class _BedrockRuntimeClient:
    meta: _ClientMeta
    async def converse_stream(self, **kwargs: object) -> dict[str, Any]: ...

class Session:
    def client(
        self, **kwargs: object
    ) -> AbstractAsyncContextManager[_BedrockRuntimeClient]: ...
