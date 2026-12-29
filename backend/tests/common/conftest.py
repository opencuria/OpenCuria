"""Fixtures of the tests that need real Redis transport."""

from __future__ import annotations

import pytest
from redis.asyncio import Redis

from tests.support.redis_server import RedisServer, redis_available


@pytest.fixture
async def redis_server():
    """Start a Redis server of its own that a test may stop and start."""
    if not redis_available():
        pytest.skip("redis-server is required for cross-process relay tests")
    server = RedisServer()
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


@pytest.fixture
async def relay_redis(redis_server: RedisServer):
    """Yield the URL of an own Redis server and a client."""
    async with Redis.from_url(redis_server.url) as redis:
        yield redis_server.url, redis
