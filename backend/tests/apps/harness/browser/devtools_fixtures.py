"""A scripted DevTools endpoint behind a fake ``open_tcp``.

The backend reaches the shared browser only through ``open_tcp`` streams:
one HTTP request for ``/json/version``, then one WebSocket. This fake
speaks both on the server side (wsproto) and answers DevTools commands
with a handler, recording every command it received.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from typing_extensions import override
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    CloseConnection,
    Ping,
    RejectConnection,
    Request,
    TextMessage,
)

from apps.harness.access.base import WorkspaceByteStream
from tests.apps.harness.support.fakes import FakeAccessor

#: Answers one command (method, params, session id) with a result, or raises
#: :class:`DevToolsError` for an error reply.
Handler = Callable[[str, dict[str, Any], str | None], dict[str, Any]]
BROWSER_PATH = "/devtools/browser/fake"


class DevToolsError(Exception):
    """The browser answers the command with an error."""


@dataclass
class Command:
    """One DevTools command the fake received."""

    method: str
    params: dict[str, Any]
    session_id: str | None


class _Stream(WorkspaceByteStream):
    """One TCP stream: an HTTP request or a WebSocket, decided by its first bytes."""

    def __init__(self, devtools: FakeDevTools) -> None:
        super().__init__("ws-1", "conn")
        self.devtools = devtools
        self.outbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.ws: WSConnection | None = None
        self.closed = False

    @override
    async def send(self, data: bytes) -> None:
        devtools = self.devtools
        if self.ws is None and data.startswith(b"GET /json/version"):
            body = json.dumps(
                {"webSocketDebuggerUrl": f"ws://127.0.0.1:39222{BROWSER_PATH}"}
            ).encode()
            head = f"HTTP/1.1 {devtools.http_status} Answer\r\n"
            if devtools.content_length:
                head += f"Content-Length: {len(body)}\r\n"
            await self.outbox.put(head.encode() + b"\r\n" + body)
            await self.outbox.put(b"")
            return
        if self.ws is None:
            self.ws = WSConnection(ConnectionType.SERVER)
        self.ws.receive_data(data)
        for event in self.ws.events():
            if isinstance(event, Request):
                devtools.paths.append(event.target)
                if devtools.upgrade == "reject":
                    await self.outbox.put(self.ws.send(RejectConnection()))
                elif devtools.upgrade == "drop":
                    await self.outbox.put(b"")
                else:
                    await self.outbox.put(self.ws.send(AcceptConnection()))
            elif isinstance(event, TextMessage):
                await self._answer(json.loads(event.data))
            elif isinstance(event, CloseConnection):
                await self.outbox.put(b"")

    async def _answer(self, message: dict[str, Any]) -> None:
        assert self.ws is not None
        command = Command(
            message["method"], message.get("params", {}), message.get("sessionId")
        )
        self.devtools.commands.append(command)
        reply: dict[str, Any] = {"id": message["id"]}
        try:
            reply["result"] = self.devtools.handler(
                command.method, command.params, command.session_id
            )
        except DevToolsError as exc:
            reply["error"] = {"code": -32000, "message": str(exc)}
        devtools = self.devtools
        if devtools.silent:
            return
        if command.method == "Browser.close":
            await self.outbox.put(self.ws.send(CloseConnection(code=1000)))
            return
        if devtools.chatty:
            # Events, a ping and non-object messages arrive between answers.
            event = {"method": "Target.targetCreated", "params": {}}
            await self.outbox.put(self.ws.send(TextMessage(data=json.dumps(event))))
            await self.outbox.put(self.ws.send(TextMessage(data="[1]")))
            await self.outbox.put(self.ws.send(Ping(payload=b"hi")))
        text = json.dumps(reply)
        if devtools.oversized:
            text += " " * (16 * 1024 * 1024)
        half = len(text) // 2
        await self.outbox.put(
            self.ws.send(TextMessage(data=text[:half], message_finished=False))
        )
        await self.outbox.put(self.ws.send(TextMessage(data=text[half:])))

    @override
    async def receive(self) -> bytes:
        return await self.outbox.get()

    @override
    async def send_eof(self) -> None:
        return None

    @override
    async def aclose(self) -> None:
        self.closed = True
        await self.outbox.put(b"")

    @override
    async def wait_closed(self) -> int | None:
        return 0


@dataclass
class FakeDevTools:
    """The shared browser's DevTools port, scripted by *handler*."""

    handler: Handler
    commands: list[Command] = field(default_factory=list[Command])
    paths: list[str] = field(default_factory=list[str])
    streams: list[_Stream] = field(default_factory=list[_Stream])
    #: Never answer commands (a hung browser).
    silent: bool = False
    #: Refuse connections (the browser does not run).
    down: bool = False
    #: Status and Content-Length of the ``/json/version`` answer.
    http_status: int = 200
    content_length: bool = True
    #: Answer the WebSocket upgrade: "accept", "reject" or "drop".
    upgrade: str = "accept"
    #: Send events, a non-object message and a ping before each answer.
    chatty: bool = False
    #: Answer with a message beyond the client's size limit.
    oversized: bool = False

    def accessor(self) -> DevToolsAccessor:
        """A workspace accessor whose ``open_tcp`` reaches this endpoint."""
        return DevToolsAccessor(self)

    def methods(self) -> list[str]:
        """The command names received, oldest first."""
        return [command.method for command in self.commands]


class DevToolsAccessor(FakeAccessor):
    """A fake accessor that tunnels TCP to :class:`FakeDevTools`."""

    def __init__(self, devtools: FakeDevTools) -> None:
        super().__init__()
        self.devtools = devtools
        self.tcp: list[tuple[str, int]] = []

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        self.tcp.append((host, port))
        if self.devtools.down:
            raise ConnectionRefusedError("connection refused")
        stream = _Stream(self.devtools)
        self.devtools.streams.append(stream)
        return stream


@dataclass
class LoginTab:
    """A browser with a background tab and the active tab a login page shows."""

    origin: str = "https://github.com"
    frames: list[str] = field(default_factory=list[str])
    fields: list[str] = field(default_factory=lambda: ["username", "password"])
    #: Where the form submits to; "" means the page's own origin.
    action: str | None = ""
    submit: str = "clicked"
    reject_fill: bool = False
    #: The background tab is closing and never answers.
    closing_background: bool = False

    def answer(
        self, method: str, params: dict[str, Any], session: str | None
    ) -> dict[str, Any]:
        """Answer the DevTools commands ``browser_login`` sends."""
        if method == "Runtime.evaluate":
            return self._evaluate(params, session)
        if method == "Runtime.callFunctionOn":
            return self._call(params)
        answers = {
            "Target.getTargets": lambda: {
                "targetInfos": [
                    {"targetId": "worker", "type": "service_worker"},
                    {"targetId": "background", "type": "page"},
                    {"targetId": "active", "type": "page"},
                ]
            },
            "Target.attachToTarget": lambda: {"sessionId": f"s-{params['targetId']}"},
            "Page.getFrameTree": self._frame_tree,
            "Page.createIsolatedWorld": lambda: {"executionContextId": 7},
            "Input.dispatchKeyEvent": dict,
        }
        return answers[method]()

    def _frame_tree(self) -> dict[str, Any]:
        children = [
            {"frame": {"id": f"f{index}", "securityOrigin": origin}}
            for index, origin in enumerate(self.frames)
        ]
        frame = {"id": "top", "securityOrigin": self.origin}
        return {"frameTree": {"frame": frame, "childFrames": children}}

    def _evaluate(self, params: dict[str, Any], session: str | None) -> dict[str, Any]:
        if "iframe" in params["expression"]:
            return {"result": {"value": []}}
        if "contextId" not in params:
            if self.closing_background and session == "s-background":
                raise DevToolsError("Target closed")
            visible = session == "s-active"
            return {"result": {"value": ["visible" if visible else "hidden", visible]}}
        action = self.origin if self.action == "" else self.action
        return {"result": {"value": {"fields": self.fields, "action": action}}}

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        if "arguments" not in params:
            return {"result": {"value": self.submit}}
        if self.reject_fill:
            raise DevToolsError("Cannot find context")
        return {"result": {"value": True}}
