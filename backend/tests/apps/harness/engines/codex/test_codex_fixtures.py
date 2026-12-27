"""The local stand-in for a guest's processes ends them like a guest does."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.apps.harness.engines.codex.codex_fixtures import ByteStream


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


@pytest.mark.parametrize("server", ["exec cat", "exec sleep 60"])
async def test_a_closed_server_leaves_nothing_behind_that_writes(tmp_path, server):
    """Codex may still fetch plugins into its home, which is moved afterwards."""
    left = tmp_path / "left"
    writer = f"while :; do echo >> {left}; sleep 0.01; done >/dev/null 2>&1 &"
    process = await asyncio.create_subprocess_exec(
        *("sh", "-c", f"{writer} echo ready; {server}"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    stream = ByteStream(process, tmp_path)
    assert await stream.receive() == b"ready\n"

    await asyncio.wait_for(stream.aclose(), 20)

    assert process.returncode is not None
    written = _size(left)
    await asyncio.sleep(0.2)
    assert _size(left) == written
