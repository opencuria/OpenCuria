"""The relay's container: what the Dockerfile ships and how Compose checks it.

A whole-project test (it reads the build files, not a module), so it stays out
of the mutation test selection, whose copy of the project has no build files.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[2]


def test_the_contract_generator_is_left_out_of_the_image():
    """The image carries the request handling, not the contract tool."""
    ignored = (PROJECT / ".dockerignore").read_text().splitlines()

    assert "push_proxy/contract.py" in ignored
    assert "COPY push_proxy ./push_proxy" in (PROJECT / "Dockerfile").read_text()


def _health_check(port: int) -> list[str]:
    """Return the health check command of compose.yml, pointed at *port*."""
    compose = (PROJECT / "compose.yml").read_text()
    script = re.search(r"- bash.*\n\s+- -c\n\s+- >-\n((?: {8}\S.*\n)+)", compose)
    assert script is not None, "compose.yml has no bash health check"
    # Folded YAML text; $$ is Compose's escape for a dollar sign.
    text = " ".join(script[1].split()).replace("$$", "$")
    assert "/dev/tcp/127.0.0.1/8080 " in text
    return ["bash", "-c", text.replace("/8080 ", f"/{port} ")]


@pytest.mark.parametrize(
    ("answer", "healthy"),
    [("200 OK", True), ("503 Service Unavailable", False)],
)
def test_the_health_check_reads_the_status(answer: str, healthy: bool):
    """The check asks /healthz and tells a working proxy from a failing one."""
    requests: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        requests.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(f"HTTP/1.1 {answer}\r\n\r\n".encode())
        writer.close()

    async def check() -> int:
        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            command = _health_check(server.sockets[0].getsockname()[1])
            process = await asyncio.create_subprocess_exec(*command)
            return await asyncio.wait_for(process.wait(), 10)

    assert (asyncio.run(check()) == 0) is healthy
    assert requests[0].startswith(b"GET /healthz HTTP/1.0\r\n")
