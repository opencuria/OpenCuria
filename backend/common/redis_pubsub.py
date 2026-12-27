"""Redis connections for messages between the backend processes.

Pub/sub keeps nothing: whoever is not subscribed misses a message for good. A
subscriber therefore has to notice soon that its connection is gone, and to know
once it listens again that something may be missing.
"""

from __future__ import annotations

import socket

from redis.asyncio import Redis

#: Pause before a lost subscription is opened again.
RECONNECT_DELAY = 1.0

#: Notices a dead connection within half a minute (macOS lacks these).
_KEEPALIVE = {
    getattr(socket, option): value
    for option, value in (
        ("TCP_KEEPIDLE", 15),
        ("TCP_KEEPINTVL", 5),
        ("TCP_KEEPCNT", 3),
    )
    if hasattr(socket, option)
}


def pubsub_redis(redis_url: str) -> Redis:
    """Return a client whose subscriptions notice a connection that died."""
    return Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_keepalive=True,
        socket_keepalive_options=_KEEPALIVE,
    )
