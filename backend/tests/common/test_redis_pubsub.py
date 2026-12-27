"""Connections for pub/sub notice when Redis is gone."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import pytest
from redis.exceptions import RedisError

from common.redis_pubsub import pubsub_redis


async def test_a_subscription_hears_text_and_notices_the_end_of_redis(
    redis_server, relay_redis
):
    url, publisher = relay_redis
    redis = pubsub_redis(url)
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe("news")
        await publisher.publish("news", "hello")
        heard = [await anext(aiter(pubsub.listen())) for _ in range(2)]
        assert [each["type"] for each in heard] == ["subscribe", "message"]
        assert heard[1]["data"] == "hello"

        waiting = asyncio.ensure_future(anext(aiter(pubsub.listen())))
        await asyncio.sleep(0.05)
        await redis_server.stop()
        with pytest.raises(RedisError):
            await asyncio.wait_for(waiting, 2)
    finally:
        await pubsub.aclose()
        await redis.aclose()


async def test_a_dead_peer_is_noticed_within_half_a_minute(relay_redis):
    """Without probes a subscriber would wait for hours on a vanished host."""
    url, _ = relay_redis
    redis = pubsub_redis(url)
    pubsub: Any = redis.pubsub()
    try:
        await pubsub.subscribe("news")
        sock = pubsub.connection._writer.get_extra_info("socket")
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        idle, interval, count = (
            sock.getsockopt(socket.IPPROTO_TCP, option)
            for option in (
                socket.TCP_KEEPIDLE,
                socket.TCP_KEEPINTVL,
                socket.TCP_KEEPCNT,
            )
        )
        assert idle + interval * count <= 30
    finally:
        await pubsub.aclose()
        await redis.aclose()
