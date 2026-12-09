"""Requests to the push proxy's HTTP API that several test modules send."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine, Sequence

import httpx
from starlette.applications import Starlette
from starlette.types import Message

from .conftest import APNS_TOKEN, IOS_APP, AppClient, Backend, ciphertext

#: The client's whole body in one ASGI message: an empty JSON object.
EMPTY_OBJECT: Message = {
    "type": "http.request",
    "body": b"{}",
    "more_body": False,
}
#: Where raw requests come from unless a test says otherwise.
RAW_PEER = ("203.0.113.9", 4711)


def register(
    client: AppClient, backend: Backend, headers=None, **overrides
) -> httpx.Response:
    """Register an iOS alert token (by default) for *backend*.

    The optional parameters stay unannotated, so callers may spread mappings
    of any value type into the body.
    """
    body = {
        "platform": "ios",
        "app_id": IOS_APP,
        "environment": "production",
        "kind": "alert",
        "token": APNS_TOKEN,
        "server_key": backend.server_key,
        **overrides,
    }
    return client.post("/v1/registrations", json=body, headers=headers)


def handle_for(client: AppClient, backend: Backend, **overrides) -> str:
    """Register like ``register`` and return the handle."""
    response = register(client, backend, **overrides)
    assert response.status_code == 201, response.text
    return response.json()["handle"]


def push(
    client: AppClient, backend: Backend, handle: str, authorization=None, **overrides
) -> httpx.Response:
    """Push an alert (by default) to *handle*, signed by *backend*."""
    body = {"handle": handle, "type": "alert", "payload": ciphertext(), **overrides}
    return client.post(
        "/v1/push",
        json=body,
        headers={"authorization": authorization or backend.authorization()},
    )


def raw_post(
    app: Starlette,
    path: str,
    messages: Sequence[Message],
    *,
    content_length: int | None = 4000,
    peer: tuple[str, int] | None = RAW_PEER,
) -> tuple[Callable[[], Coroutine[object, object, None]], list[Message]]:
    """A POST straight to the ASGI app, from *peer* (``None``: no peer address).

    The client sends the ASGI *messages* one after the other and then stalls,
    never sending more. Returns the coroutine function that runs the request
    and the list of messages the app sends.
    """
    pending = list(messages)
    sent: list[Message] = []

    async def receive() -> Message:
        if not pending:
            await asyncio.Event().wait()
        return pending.pop(0)

    async def send(message: Message) -> None:
        sent.append(message)

    headers = (
        [] if content_length is None else [(b"content-length", b"%d" % content_length)]
    )
    scope: dict[str, object] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "server": ("push.example.test", 80),
    }
    if peer is not None:
        scope["client"] = peer

    async def run() -> None:
        await app(scope, receive, send)

    return run, sent


def response_status(sent: Sequence[Message]) -> int:
    """The HTTP status among the ASGI messages an app sent."""
    code = next(m["status"] for m in sent if m["type"] == "http.response.start")
    assert isinstance(code, int)
    return code


def response_json(sent: Sequence[Message]) -> object:
    """The JSON body among the ASGI messages an app sent."""
    body = b"".join(
        chunk
        for message in sent
        if message["type"] == "http.response.body"
        and isinstance(chunk := message.get("body", b""), bytes)
    )
    return json.loads(body)
