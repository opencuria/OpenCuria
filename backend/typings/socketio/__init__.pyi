"""Minimal stubs for python-socketio, covering what the backend uses."""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, TypeVar, overload

from . import exceptions as exceptions
from . import packet as packet

_H = TypeVar("_H", bound=Callable[..., Any])

class AsyncManager:
    # Of each namespace, the rooms (None: every client) and who of this process
    # is in them, by Socket.IO session id.
    rooms: Mapping[str, Mapping[str | None, Mapping[str, str]]]
    def initialize(self) -> None: ...
    def is_connected(self, sid: str, namespace: str) -> bool: ...
    # Pairs of Socket.IO and Engine.IO session ids; no room: every client.
    def get_participants(
        self, namespace: str, room: str | None
    ) -> Iterable[tuple[str, str]]: ...

class AsyncRedisManager(AsyncManager):
    def __init__(
        self,
        url: str = "redis://localhost:6379/0",
        channel: str = "socketio",
        write_only: bool = False,
        logger: object = None,
        json: object = None,
        redis_options: dict[str, object] | None = None,
    ) -> None: ...
    # The pub/sub managers default the namespace (the base class requires it).
    async def emit(
        self,
        event: str,
        data: object,
        namespace: str | None = None,
        room: str | None = None,
        skip_sid: str | list[str] | None = None,
        callback: Callable[..., object] | None = None,
        **kwargs: object,
    ) -> None: ...

class AsyncServer:
    handlers: dict[str, dict[str, Callable[..., Any]]]
    manager: AsyncManager
    manager_initialized: bool
    packet_class: type[packet.Packet]
    eio: Any
    def __init__(
        self,
        client_manager: AsyncManager | None = None,
        logger: bool = False,
        json: object = None,
        async_handlers: bool = True,
        namespaces: list[str] | str | None = None,
        **kwargs: object,
    ) -> None: ...
    async def emit(
        self,
        event: str,
        data: object = None,
        to: str | list[str] | None = None,
        room: str | list[str] | None = None,
        skip_sid: str | list[str] | None = None,
        namespace: str | None = None,
        callback: Callable[..., object] | None = None,
        ignore_queue: bool = False,
    ) -> None: ...
    # Declared without ``async`` like any awaitable-returning method; the
    # library's ``timeout`` parameter name is part of its API.
    def call(
        self,
        event: str,
        data: object = None,
        to: str | None = None,
        sid: str | None = None,
        namespace: str | None = None,
        timeout: float = 60,
        ignore_queue: bool = False,
    ) -> Awaitable[object]: ...
    @overload
    def on(
        self, event: str, handler: None = None, namespace: str | None = None
    ) -> Callable[[_H], _H]: ...
    @overload
    def on(
        self, event: str, handler: Callable[..., Any], namespace: str | None = None
    ) -> None: ...
    async def enter_room(
        self, sid: str, room: str, namespace: str | None = None
    ) -> None: ...
    async def leave_room(
        self, sid: str, room: str, namespace: str | None = None
    ) -> None: ...
    async def close_room(self, room: str, namespace: str | None = None) -> None: ...
    async def get_session(
        self, sid: str, namespace: str | None = None
    ) -> dict[str, Any]: ...
    async def save_session(
        self, sid: str, session: dict[str, Any], namespace: str | None = None
    ) -> None: ...
    async def disconnect(
        self, sid: str, namespace: str | None = None, ignore_queue: bool = False
    ) -> None: ...
    async def shutdown(self) -> None: ...

class ASGIApp:
    def __init__(
        self,
        socketio_server: AsyncServer,
        other_asgi_app: object = None,
        static_files: dict[str, object] | None = None,
        socketio_path: str = "socket.io",
        on_startup: Callable[[], object] | None = None,
        on_shutdown: Callable[[], object] | None = None,
    ) -> None: ...
    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None: ...
