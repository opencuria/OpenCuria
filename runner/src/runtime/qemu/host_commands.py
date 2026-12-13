"""Host programs the QEMU runtime runs (qemu-img, ssh-keygen, nft, ip, ...).

The one place that starts a host process: an argv list, never a shell, and
the program always as an absolute path from an absolute ``PATH`` entry (an
empty or relative entry would run a program planted in the working
directory). Blocking runs are bounded by a timeout and capture text;
asynchronous tool runs capture bytes.
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import subprocess
from collections.abc import Sequence


def _absolute_directories(search_path: str) -> str:
    """Keep the absolute entries of *search_path*.

    An empty or relative entry names the working directory, from which a
    planted executable would run as the runner's user.
    """
    entries = search_path.split(os.pathsep)
    return os.pathsep.join(entry for entry in entries if os.path.isabs(entry))


def host_program(name: str, *, search_path: str | None = None) -> str:
    """Return the absolute path of host program *name* on ``PATH``.

    ``search_path`` replaces ``PATH``; without either, the system default path
    is searched, as starting a program does. Only absolute directories are
    searched. A missing program raises ``FileNotFoundError``, like starting it
    would.
    """
    path = (
        search_path if search_path is not None else os.environ.get("PATH", os.defpath)
    )
    found = shutil.which(name, path=_absolute_directories(path))
    if found is None or not os.path.isabs(found):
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


async def _spawn_tool(argv: Sequence[str]) -> tuple[int | None, bytes, bytes]:
    """Run a host tool from an argv list; return its status and output.

    ``argv[0]`` is a program name or an absolute path; a missing program
    raises ``FileNotFoundError`` before anything starts.
    """
    program = host_program(argv[0])
    proc = await asyncio.create_subprocess_exec(
        program,
        *argv[1:],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    return proc.returncode, stdout, stderr


async def run_tool(argv: Sequence[str], *, failure: str) -> bytes:
    """Run a host tool without blocking the event loop; return its stdout.

    A nonzero exit raises ``RuntimeError`` with *failure* and the tool's
    standard error.
    """
    returncode, stdout, stderr = await _spawn_tool(argv)
    if returncode != 0:
        raise RuntimeError(f"{failure}: {stderr.decode()}")
    return stdout


async def run_tool_status(argv: Sequence[str]) -> tuple[int | None, bytes]:
    """Run a host tool without blocking the event loop; return status and stdout.

    For callers that answer a failure themselves; standard error is dropped.
    """
    returncode, stdout, _ = await _spawn_tool(argv)
    return returncode, stdout
