"""Socket.IO transport infrastructure shared by services and adapters.

Owns the process-wide python-socketio ``AsyncServer`` and the in-process
registry of frontend workspace subscriptions, plus ``emit_to_frontend``
which fans events out to subscribed frontend clients.

Feature services and protocol adapters use this shared transport without
importing another feature context. The ASGI Socket.IO adapter registers event
handlers when it builds the app; this module owns no application policy.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import TypeVar

import socketio
import structlog
from django.conf import settings as django_settings
from typing_extensions import override

from common.generated import realtime_runner as runner_protocol
from common.generated.realtime_frontend import SERVER_RESTARTING, ServerEvent
from common.socketio_events import RedisEventManager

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
#: Socket.IO namespace of the browser and mobile clients.
FRONTEND_NAMESPACE = "/frontend"
#: How long the clients' last event has to leave before their connections end.
_NOTICE_SECONDS = 0.2
#: Redis pub/sub channel of the Socket.IO server every backend process shares;
#: the lifecycle worker publishes on it too (``recover_lifecycle``).
SOCKETIO_REDIS_CHANNEL = "opencuria-runner"


class BoundedPacket(socketio.packet.Packet):
    """Socket.IO packet with bounded attachments and encoded size.

    Decoding rejects packets announcing more than ``MAX_BINARY_ATTACHMENTS``
    attachments (python-socketio drops the packet). Encoding refuses messages
    above ``SOCKETIO_MAX_FRAME_BYTES``, which the receiver would answer by
    closing the whole connection; the emitting caller gets ``ValueError``.
    """

    @override
    def decode(self, encoded_packet: str | bytes) -> int:
        """Decode like python-socketio, then enforce the attachment cap.

        python-socketio 5.20+ already refuses more than 10 attachments while
        it reads the count; this check applies the lower cap to every release.
        """
        attachments = super().decode(encoded_packet)
        if attachments and attachments > MAX_BINARY_ATTACHMENTS:
            raise ValueError(f"Socket.IO packet announces {attachments} attachments")
        return attachments

    @override
    def encode(self) -> str | bytes | list[str | bytes]:
        """Encode like python-socketio, then enforce the frame limit."""
        encoded = super().encode()
        runner_protocol.check_frame_size(encoded)
        return encoded


@dataclass
class _ServerHolder:
    """The process-wide Socket.IO server, created on first use."""

    server: socketio.AsyncServer | None = None
    #: Told that events to the clients or their answers may be lost.
    missed: Callable[[], None] | None = None
    #: End frontend sessions that may have missed events (tasks have to be
    #: referenced while they run).
    renewals: set[asyncio.Task[None]] = field(default_factory=set[asyncio.Task[None]])


_server = _ServerHolder()

# Frontend subscription tracking: workspace_id -> set of frontend sids
_frontend_subscriptions: dict[str, set[str]] = defaultdict(set)
# Reverse mapping: frontend sid -> set of workspace_ids
_frontend_sid_workspaces: dict[str, set[str]] = defaultdict(set)
# Authenticated user of every connected frontend sid
_frontend_users: dict[str, str] = {}


def _client_manager() -> socketio.AsyncManager:
    """Return the manager that fans events out to the clients of every process.

    The API server and the execution service share clients through Redis
    pub/sub; without ``SOCKETIO_REDIS_URL`` (the test suite) events stay in
    this process and no Redis connection is opened.
    """
    redis_url: str | None = django_settings.SOCKETIO_REDIS_URL
    if redis_url is None:
        return socketio.AsyncManager()
    return RedisEventManager(
        redis_url, channel=SOCKETIO_REDIS_CHANNEL, missed=_events_missed
    )


def _events_missed() -> None:
    """Make up for events other processes emitted while this one did not listen."""
    if _frontend_users:
        renewal = asyncio.get_running_loop().create_task(_renew_frontends())
        _server.renewals.add(renewal)
        renewal.add_done_callback(_server.renewals.discard)
    if _server.missed is not None:
        _server.missed()


async def _renew_frontends() -> None:
    """End every frontend session here: its client connects again and reloads."""
    sio = get_sio_server()
    logger.info("frontend_sessions_renewed", clients=len(_frontend_users))
    for sid in list(_frontend_users):
        await sio.disconnect(sid, namespace=FRONTEND_NAMESPACE)


async def tell_frontends_of_end() -> None:
    """Tell the clients of this process that it ends: another one answers them.

    The server then closes their WebSockets with 1012, after which every client
    connects again by itself. One without a WebSocket waits in an HTTP request
    that would hold up the end, so its session is closed here.
    """
    sio = get_sio_server()
    await sio.emit(
        SERVER_RESTARTING, {}, namespace=FRONTEND_NAMESPACE, ignore_queue=True
    )
    for socket in list(sio.eio.sockets.values()):
        if not socket.upgraded:
            await socket.close(wait=False)
    await asyncio.sleep(_NOTICE_SECONDS)


def share_events(missed: Callable[[], None]) -> None:
    """Exchange events with the other backend processes from now on.

    *missed* is called whenever events to the clients of this process, or their
    answers to calls of this process, may be lost: whoever waits has to repeat.
    """
    _server.missed = missed
    sio = get_sio_server()
    if not sio.manager_initialized:
        # As the server does for its first client; other processes have none.
        sio.manager_initialized = True
        sio.manager.initialize()


def get_sio_server() -> socketio.AsyncServer:
    """Get or create the Socket.IO server singleton (without handlers)."""
    if _server.server is None:
        cors_origins = getattr(django_settings, "SIO_CORS_ALLOWED_ORIGINS", "*")
        _server.server = socketio.AsyncServer(
            async_mode="asgi",
            client_manager=_client_manager(),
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
    return _server.server


def holds_runner(sid: str) -> bool:
    """Whether a runner's session *sid* is connected to this very process.

    What a runner sends arrives only there, while events to it reach it from
    every process: during an update two API servers run side by side.
    """
    return get_sio_server().manager.is_connected(sid, "/")


def holds_any_runner() -> bool:
    """Whether a runner is connected to this very process."""
    return any(True for _ in get_sio_server().manager.get_participants("/", None))


def user_room(user_id: str) -> str:
    """Room every frontend client of *user_id* joins when it connects."""
    return f"user:{user_id}"


def workspace_room(workspace_id: str) -> str:
    """Room of the owner's frontend clients watching a workspace."""
    return f"workspace:{workspace_id}"


def shared_workspace_room(workspace_id: str) -> str:
    """Room of the other members' frontend clients watching a shared workspace.

    Members never join the owner's room, so revoking the share empties this
    room alone (:func:`close_shared_workspace_room`).
    """
    return f"workspace:{workspace_id}:shared"


def register_frontend(sid: str, user_id: str) -> None:
    """Record the authenticated user of a connected frontend client."""
    _frontend_users[sid] = user_id


def frontend_user(sid: str) -> str | None:
    """Return the user of a connected frontend client, if it is connected."""
    return _frontend_users.get(sid)


def has_frontends() -> bool:
    """Whether a frontend client is connected to this process."""
    return bool(_frontend_users)


def workspace_subscribers(workspace_id: str, user_id: str) -> set[str]:
    """Return the connected frontend sids of *user_id* watching a workspace."""
    return {
        sid
        for sid in _frontend_subscriptions.get(workspace_id, ())
        if _frontend_users.get(sid) == user_id
    }


def watched_workspaces(sid: str) -> list[str]:
    """Return the workspaces whose events a connected client watches."""
    return list(_frontend_sid_workspaces.get(sid, ()))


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


def frontend_rooms(prefix: str) -> dict[str, list[str]]:
    """Return the rooms that start with *prefix* and which clients are in them.

    Only the clients connected to this very process, as with everything a
    client sends: other processes know theirs.
    """
    rooms = get_sio_server().manager.rooms.get(FRONTEND_NAMESPACE, {})
    return {
        room: list(clients)
        for room, clients in rooms.items()
        if room is not None and room.startswith(prefix)
    }


def in_frontend_room(sid: str, room: str) -> bool:
    """Whether a client connected to this process is in *room*."""
    rooms = get_sio_server().manager.rooms.get(FRONTEND_NAMESPACE, {})
    return sid in rooms.get(room, {})


async def join_frontend_room(sid: str, room: str) -> None:
    """Add a client to *room*, whichever process it is connected to."""
    await get_sio_server().enter_room(sid, room, namespace=FRONTEND_NAMESPACE)


async def leave_frontend_room(sid: str, room: str) -> None:
    """Remove a client from *room*, whichever process it is connected to."""
    await get_sio_server().leave_room(sid, room, namespace=FRONTEND_NAMESPACE)


async def close_frontend_room(room: str) -> None:
    """Remove every client from *room*, whichever process it is connected to."""
    await get_sio_server().close_room(room, namespace=FRONTEND_NAMESPACE)


async def emit_to_frontend(
    event: ServerEvent[P],
    data: P,
    workspace_id: str,
    *,
    user_ids: Collection[str] = (),
) -> None:
    """
    Emit an event to all frontend clients subscribed to a workspace.

    With *user_ids* the event also reaches every client of those users, e.g.
    so a workspace created elsewhere appears without a subscription; a client
    in several rooms receives it once. Feature services publish workspace
    events here; protocol adapters own authentication and authorize
    subscriptions before registering them.
    """
    sio = get_sio_server()
    rooms = [
        workspace_room(workspace_id),
        shared_workspace_room(workspace_id),
        *(user_room(user_id) for user_id in user_ids),
    ]
    try:
        await sio.emit(event, data, to=rooms, namespace=FRONTEND_NAMESPACE)
    except Exception:
        # Best effort: a failed fan-out must never fail the publishing service.
        logger.warning(
            "frontend_emit_failed",
            event_name=str(event),
            workspace_id=workspace_id,
            exc_info=True,
            secret_safe=True,
        )


async def emit_to_rooms(event: ServerEvent[P], data: P, rooms: Collection[str]) -> None:
    """Emit an event to the clients in *rooms* only (e.g. a terminal's).

    The session id of a client is a room of its own. Best effort like
    :func:`emit_to_frontend`; no rooms means no emit.
    """
    if not rooms:
        return
    try:
        await get_sio_server().emit(
            event, data, to=list(rooms), namespace=FRONTEND_NAMESPACE
        )
    except Exception:
        logger.warning(
            "frontend_emit_failed",
            event_name=str(event),
            exc_info=True,
            secret_safe=True,
        )


async def close_shared_workspace_room(workspace_id: str, *, owner_id: str) -> None:
    """Remove the other members' clients from a workspace's events everywhere.

    Closing the room reaches the clients of every server process; this
    process also forgets their subscriptions. The owner's clients stay.
    """
    await get_sio_server().close_room(
        shared_workspace_room(workspace_id), namespace=FRONTEND_NAMESPACE
    )
    for sid in list(_frontend_subscriptions.get(workspace_id, ())):
        if _frontend_users.get(sid) != owner_id:
            unsubscribe_frontend(sid, workspace_id)
