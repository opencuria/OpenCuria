"""An isolated Redis server on a free port that tests may stop and start."""

from __future__ import annotations

import asyncio
import shutil
import socket

from redis.asyncio import Redis
from redis.exceptions import RedisError


def redis_available() -> bool:
    """Whether this machine can run a Redis server."""
    return shutil.which("redis-server") is not None


class RedisServer:
    """A Redis server without persistence; it keeps its port over a restart."""

    def __init__(self) -> None:
        """Reserve a free port."""
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.port = int(reservation.getsockname()[1])
        self.url = f"redis://127.0.0.1:{self.port}/0"
        self._process: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        """Start the server and wait until it answers."""
        self._process = await asyncio.create_subprocess_exec(
            "redis-server",
            *("--bind", "127.0.0.1", "--port", str(self.port)),
            *("--save", "", "--appendonly", "no"),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        async with asyncio.timeout(5), Redis.from_url(self.url) as redis:
            for _ in range(200):
                try:
                    await redis.ping()
                except RedisError:
                    await asyncio.sleep(0.02)
                else:
                    return
        raise RuntimeError("isolated Redis did not start")

    async def stop(self) -> None:
        """Kill the server; its connections break at once."""
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
