"""Minimal stubs for python-socketio, covering what the runner uses."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict, TypeVar, overload

from typing_extensions import Unpack

from . import exceptions as exceptions
from . import packet as packet

_H = TypeVar("_H", bound=Callable[..., Any])

# Typing only: the keyword options of AsyncClient.connect (python-socketio's
# reconnect loop passes them by keyword too).
class ConnectOptions(TypedDict, total=False):
    headers: dict[str, str]
    auth: dict[str, str] | Callable[..., Any] | None
    transports: list[str] | None
    namespaces: list[str] | str | None
    socketio_path: str
    wait: bool
    wait_timeout: float
    retry: bool

class AsyncClient:
    connected: bool
    packet_class: type[packet.Packet]
    eio: Any
    handlers: dict[str, dict[str, Callable[..., Any]]]
    reconnection_delay: float
    reconnection_delay_max: float
    randomization_factor: float
    # Reconnect internals the runner's reconnect tests drive directly.
    _reconnect_abort: asyncio.Event | None
    async def _handle_reconnect(self) -> None: ...
    def __init__(
        self,
        reconnection: bool = True,
        reconnection_attempts: int = 0,
        reconnection_delay: float = 1,
        reconnection_delay_max: float = 5,
        randomization_factor: float = 0.5,
        logger: bool = False,
        serializer: str | type[packet.Packet] = "default",
        json: object = None,
        handle_sigint: bool = True,
        **kwargs: object,
    ) -> None: ...
    async def connect(self, url: str, **options: Unpack[ConnectOptions]) -> None: ...
    async def wait(self) -> None: ...
    async def emit(
        self,
        event: str,
        data: object = None,
        namespace: str | None = None,
        callback: Callable[..., Any] | None = None,
    ) -> None: ...
    async def call(
        self,
        event: str,
        data: object = None,
        namespace: str | None = None,
        timeout: float = 60,
    ) -> object: ...
    @overload
    def on(
        self, event: str, handler: None = None, namespace: str | None = None
    ) -> Callable[[_H], _H]: ...
    @overload
    def on(
        self,
        event: str,
        handler: Callable[..., Awaitable[object]],
        namespace: str | None = None,
    ) -> None: ...
    def event(self, handler: _H) -> _H: ...
    async def disconnect(self) -> None: ...
    async def shutdown(self) -> None: ...

class AsyncServer:
    handlers: dict[str, dict[str, Callable[..., Any]]]
    eio: Any
    def __init__(self, **kwargs: object) -> None: ...
    def attach(self, app: object, socketio_path: str = "socket.io") -> None: ...
    async def shutdown(self) -> None: ...
    async def emit(
        self,
        event: str,
        data: object = None,
        to: str | None = None,
        room: str | None = None,
        namespace: str | None = None,
        callback: Callable[..., Any] | None = None,
    ) -> None: ...
    @overload
    def on(
        self, event: str, handler: None = None, namespace: str | None = None
    ) -> Callable[[_H], _H]: ...
    @overload
    def on(
        self, event: str, handler: Callable[..., Any], namespace: str | None = None
    ) -> None: ...
