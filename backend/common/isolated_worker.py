"""Run a worker script on untrusted input in a process of its own.

Parsers of documents and web pages can take minutes and gigabytes for a small
input. In the event loop that stops every other run, and a thread cannot be
stopped; a child process with resource limits can.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path


class WorkerFailedError(RuntimeError):
    """The worker ended without an answer: out of resources, or it crashed."""


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Kill and reap *process*, even while the caller is being cancelled."""
    # wait_for cancels communicate, not the child. Always kill and reap it,
    # including on caller cancellation; never leave a parser running.
    if process.returncode is None:
        # The process may exit between the status check and kill.
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    reaped = asyncio.create_task(process.wait())
    cancelled = False
    while not reaped.done():
        try:
            await asyncio.shield(reaped)
        except asyncio.CancelledError:
            cancelled = True
    reaped.result()
    if cancelled:
        raise asyncio.CancelledError


async def run_isolated(
    worker: Path, payload: bytes, *args: str, seconds: float
) -> bytes:
    """Return what *worker* writes for *payload* on its standard input.

    The worker sets its own CPU and memory limits, sees nothing of this
    process's environment and imports nothing from its own directory.

    Raises:
        TimeoutError: The worker took longer than *seconds*.
        WorkerFailedError: The worker ended with an error.
    """
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(worker),
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"LANG": "C.UTF-8"},
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(payload), seconds)
        if process.returncode:
            raise WorkerFailedError(f"{worker.name} ended with an error")
        return output
    finally:
        await _reap(process)
