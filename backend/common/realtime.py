"""Socket.IO transport infrastructure shared by services and adapters.

Owns the process-wide python-socketio ``AsyncServer`` and the in-process
registry of frontend workspace subscriptions, plus ``emit_to_frontend``
which fans events out to subscribed frontend clients.

Feature services and protocol adapters use this shared transport without
importing another feature context. The ASGI Socket.IO adapter registers event
handlers when it builds the app; this module owns no application policy.
"""

from __future__ import annotations

import os
from collections import defaultdict
from typing import TypeVar

import socketio
import structlog
from typing_extensions import override

from common.generated import realtime_runner as runner_protocol
from common.generated.realtime_frontend import ServerEvent

P = TypeVar("P")

logger = structlog.get_logger(__name__)

#: Largest Socket.IO message (one WebSocket frame) in either direction, from the
#: realtime contract (``entrypoint.sh`` passes it to Uvicorn as ``--ws-max-size``).
#: Engine.IO decodes every message before authentication, so this bounds
#: anonymous work; larger payloads travel as chunk events.
SOCKETIO_MAX_FRAME_BYTES = runner_protocol.SOCKETIO_MAX_FRAME_BYTES
#: Binary attachments one packet may announce. Clients send base64 JSON, so
#: this only stops a client from pinning many frames in memory per packet.
MAX_BINARY_ATTACHMENTS = 8


class BoundedPacket(socketio.packet.Packet):
    """Socket.IO packet with bounded attachments and encoded size.

    Decoding rejects packets announcing more than ``MAX_BINARY_ATTACHMENTS``
    attachments (python-socketio drops the packet). Encoding refuses messages
    above ``SOCKETIO_MAX_FRAME_BYTES``, which the receiver would answer by
    closing the whole connection; the emitting caller gets ``ValueError``.
    """

    @override
    def decode(self, encoded_packet: str | bytes) -> int:
        """Decode like python-socketio, then enforce the attachment cap."""
        attachments = super().decode(encoded_packet)
        if attachments and attachments > MAX_BINARY_ATTACHMENTS:
            raise ValueError(f"Socket.IO packet announces {attachments} attachments")
        return attachments

    @override
    def encode(self) -> str | bytes | list[str | bytes]:
        """Encode like python-socketio, then enforce the frame limit."""
        encoded = super().encode()
        frames = encoded if isinstance(encoded, list) else [encoded]
        for frame in frames:
            size = len(frame)
            if isinstance(frame, str) and 4 * size >= SOCKETIO_MAX_FRAME_BYTES:
                size = len(frame.encode())  # only large frames need exact bytes
            # Engine.IO prefixes text messages with a one-byte packet type.
            if size + 1 > SOCKETIO_MAX_FRAME_BYTES:
                raise ValueError(
                    f"Socket.IO message of {size} bytes exceeds the "
                    f"{SOCKETIO_MAX_FRAME_BYTES} byte frame limit"
                )
        return encoded


# The Socket.IO server — created once, shared across the app
_sio: socketio.AsyncServer | None = None

# Frontend subscription tracking: workspace_id -> set of frontend sids
_frontend_subscriptions: dict[str, set[str]] = defaultdict(set)
# Reverse mapping: frontend sid -> set of workspace_ids
_frontend_sid_workspaces: dict[str, set[str]] = defaultdict(set)
# Authenticated user of every connected frontend sid
_frontend_users: dict[str, str] = {}


def get_sio_server() -> socketio.AsyncServer:
    """Get or create the Socket.IO server singleton (without handlers)."""
    global _sio
    if _sio is None:
        from django.conf import settings as django_settings

        cors_origins = getattr(django_settings, "SIO_CORS_ALLOWED_ORIGINS", "*")
        _sio = socketio.AsyncServer(
            async_mode="asgi",
            client_manager=socketio.AsyncRedisManager(
                os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
                channel="opencuria-runner",
            ),
            cors_allowed_origins=cors_origins,
            logger=False,
            engineio_logger=False,
            serializer=BoundedPacket,
            max_http_buffer_size=SOCKETIO_MAX_FRAME_BYTES,
            # The runner answers server->client events with Socket.IO
            # ACKs (``sio.call``); without an active Engine.IO monitor
            # task, a stalled socket is never pinged/closed and ACKs can
            # hang until the caller's timeout. Keep the monitor enabled
            # explicitly so control calls fail fast instead of hanging.
            monitor_clients=True,
            ping_interval=25,
            ping_timeout=20,
        )
    return _sio


def user_room(user_id: str) -> str:
    """Room every frontend client of *user_id* joins when it connects."""
    return f"user:{user_id}"


def register_frontend(sid: str, user_id: str) -> None:
    """Record the authenticated user of a connected frontend client."""
    _frontend_users[sid] = user_id


def frontend_user(sid: str) -> str | None:
    """Return the user of a connected frontend client, if it is connected."""
    return _frontend_users.get(sid)


def workspace_subscribers(workspace_id: str, user_id: str) -> set[str]:
    """Return the connected frontend sids of *user_id* watching a workspace."""
    return {
        sid
        for sid in _frontend_subscriptions.get(workspace_id, ())
        if _frontend_users.get(sid) == user_id
    }


def subscribe_frontend(sid: str, workspace_id: str) -> None:
    """Subscribe frontend client *sid* to events of *workspace_id*."""
    _frontend_subscriptions[workspace_id].add(sid)
    _frontend_sid_workspaces[sid].add(workspace_id)


def unsubscribe_frontend(sid: str, workspace_id: str) -> None:
    """Unsubscribe frontend client *sid* from events of *workspace_id*."""
    _frontend_subscriptions[workspace_id].discard(sid)
    if not _frontend_subscriptions[workspace_id]:
        del _frontend_subscriptions[workspace_id]
    _frontend_sid_workspaces[sid].discard(workspace_id)


def drop_frontend(sid: str) -> None:
    """Remove the identity and every workspace subscription of a client."""
    _frontend_users.pop(sid, None)
    workspace_ids = _frontend_sid_workspaces.pop(sid, set())
    for ws_id in workspace_ids:
        _frontend_subscriptions[ws_id].discard(sid)
        if not _frontend_subscriptions[ws_id]:
            del _frontend_subscriptions[ws_id]


async def emit_to_frontend(
    event: ServerEvent[P],
    data: P,
    workspace_id: str,
    *,
    user_id: str | None = None,
) -> None:
    """
    Emit an event to all frontend clients subscribed to a workspace.

    With *user_id* the event also reaches every client of that user, e.g. so a
    workspace created elsewhere appears without a subscription; a client in
    both rooms receives it once. Feature services publish workspace events
    here; protocol adapters own authentication and authorize subscriptions
    before registering them.
    """
    sio = get_sio_server()
    room = f"workspace:{workspace_id}"
    try:
        await sio.emit(
            event,
            data,
            to=[room, user_room(user_id)] if user_id else room,
            namespace="/frontend",
        )
    except Exception:
        logger.warning(
            "frontend_emit_failed", event_name=str(event), workspace_id=workspace_id
        )
