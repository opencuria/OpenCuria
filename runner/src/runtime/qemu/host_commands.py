"""Host programs the QEMU runtime runs (qemu-img, ssh-keygen, nft, ip, ...).

The one place that starts a host process: an argv list, never a shell.
Blocking runs resolve the program to an absolute path, are always bounded by
a timeout and capture text; asynchronous tool runs capture bytes.
"""

from __future__ import annotations

import asyncio
import errno
import shutil
import subprocess
from collections.abc import Sequence


def host_program(name: str, *, search_path: str | None = None) -> str:
    """Return the absolute path of host program *name* on ``PATH``.

    ``search_path`` replaces ``PATH``.
    A missing program raises ``FileNotFoundError``, like starting it would.
    """
    found = shutil.which(name, path=search_path)
    if found is None:
        raise FileNotFoundError(errno.ENOENT, f"Host program not found: {name}", name)
    return found


def run_host_program(
    argv: Sequence[str], *, timeout: float, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a host program to completion; a nonzero exit raises.

    Raises ``subprocess.CalledProcessError`` (with the captured output),
    ``subprocess.TimeoutExpired`` or ``OSError``.
    """
    return subprocess.run(  # noqa: S603 -- argv list of a resolved host program, no shell
        list(argv),
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        timeout=timeout,
    )


async def run_tool(argv: Sequence[str], *, failure: str) -> bytes:
    """Run a host tool without blocking the event loop; return its stdout.

    A nonzero exit raises ``RuntimeError`` with *failure* and the tool's
    standard error.
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"{failure}: {stderr.decode()}")
    return stdout
