"""Frontend connections authenticate by token; refusals never log token text."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
import socketio

from apps.runners.realtime import frontend_socket
from tests.support.rendered_logs import SECRET, rendered_logs


async def test_a_refused_token_is_logged_by_error_type_only(monkeypatch) -> None:
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    backend = Mock(
        validate_access_token=Mock(side_effect=ValueError(f"bad token {SECRET}"))
    )
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    connect = server.handlers["/frontend"]["connect"]

    with rendered_logs() as logs, pytest.raises(ConnectionRefusedError):
        await connect("sid-1", {}, {"token": f"jwt-{SECRET}"})

    record = logs.assert_type_only("frontend_connection_rejected", "ValueError")
    assert record["reason"] == "token"
