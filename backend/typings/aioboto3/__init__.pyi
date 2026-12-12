"""Minimal stubs for aioboto3, covering what the Bedrock adapter uses."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, TypedDict

from botocore.config import Config
from typing_extensions import Unpack

class _EventHooks:
    def register_first(self, event_name: str, handler: Callable[..., None]) -> None: ...

class _ClientMeta:
    events: _EventHooks

class _BedrockRuntimeClient:
    meta: _ClientMeta
    async def converse_stream(self, **kwargs: object) -> dict[str, Any]: ...

# The keyword options of Session.client the adapter passes.
class _ClientOptions(TypedDict, total=False):
    region_name: str | None
    endpoint_url: str | None
    aws_access_key_id: str | None
    aws_secret_access_key: str | None
    aws_session_token: str | None
    config: Config | None

class Session:
    def client(
        self, service_name: str, **options: Unpack[_ClientOptions]
    ) -> AbstractAsyncContextManager[_BedrockRuntimeClient]: ...
