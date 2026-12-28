"""Frontend connections authenticate by token; refusals never log token text."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
import socketio
from django.db import OperationalError
from socketio.exceptions import ConnectionRefusedError as HandshakeRefusedError

from apps.runners.realtime import frontend_socket
from common.exceptions import AuthenticationError
from tests.support.rendered_logs import SECRET, rendered_logs
from tests.support.socketio_clients import SocketIoClient


@pytest.mark.parametrize(
    ("auth", "failure", "told"),
    [
        (None, None, "Authentication required"),
        ("jwt", AuthenticationError("expired"), "Invalid or expired token"),
        ("jwt", OperationalError("away"), "Authentication unavailable"),
    ],
)
async def test_a_refused_client_is_told_why(monkeypatch, auth, failure, told) -> None:
    """Without the reason a client neither renews its token nor tries again."""
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    backend = Mock(validate_access_token=Mock(side_effect=failure))
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    client = SocketIoClient(server, "/frontend", {"token": auth} if auth else None)
    answers: list[str] = []
    listen = client.packet

    async def packet() -> str:
        answers.append(await listen())
        return answers[-1]

    monkeypatch.setattr(client, "packet", packet)
    await client.start()
    try:
        assert client.sid == ""
        refusal = json.loads(answers[0].removeprefix("44/frontend,"))
        assert refusal == {"message": told}
    finally:
        await client.stop()


async def test_a_refused_token_is_logged_by_error_type_only(monkeypatch) -> None:
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    backend = Mock(
        validate_access_token=Mock(
            side_effect=AuthenticationError(f"bad token {SECRET}")
        )
    )
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    connect = server.handlers["/frontend"]["connect"]

    with rendered_logs() as logs, pytest.raises(HandshakeRefusedError):
        await connect("sid-1", {}, {"token": f"jwt-{SECRET}"})

    record = logs.assert_type_only(
        "frontend_connection_rejected", "AuthenticationError"
    )
    assert record["reason"] == "token"
