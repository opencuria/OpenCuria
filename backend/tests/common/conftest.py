"""Fixtures of the tests that need real Redis transport."""

from __future__ import annotations

import asyncio
import shutil
import socket

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError


@pytest.fixture
async def relay_redis():
    """Start a Redis server of its own; yield its URL and a client."""
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for cross-process relay tests")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    process = await asyncio.create_subprocess_exec(
        executable,
        "--bind",
        "127.0.0.1",
        "--port",
        str(port),
        "--save",
        "",
        "--appendonly",
        "no",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    url = f"redis://127.0.0.1:{port}/0"
    redis = Redis.from_url(url)
    try:
        for _ in range(100):
            try:
                await redis.ping()
                break
            except RedisError:
                await asyncio.sleep(0.02)
        else:
            pytest.fail("isolated Redis did not start")
        yield url, redis
    finally:
        await redis.aclose()
        if process.returncode is None:
            process.terminate()
        await process.wait()
