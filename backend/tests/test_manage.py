"""How a ``manage.py`` command ends when it is told to."""

from __future__ import annotations

import asyncio
import signal
import sys
from asyncio.subprocess import PIPE
from pathlib import Path

MANAGE = Path(__file__).resolve().parents[1] / "manage.py"

#: Runs manage.py like a container's first process: a signal nothing handles is
#: ignored. The command says when Django hands it the control.
FIRST_PROCESS = """
import runpy, signal, sys, time
import django.core.management

def command(argv):
    print("running", flush=True)
    time.sleep(60)

signal.signal(signal.SIGTERM, signal.SIG_IGN)
django.core.management.execute_from_command_line = command
runpy.run_path(sys.argv[1], run_name="__main__")
"""


async def test_a_command_that_still_starts_ends_with_sigterm() -> None:
    """Docker would otherwise wait for it, and kill it with what it began."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", FIRST_PROCESS, str(MANAGE), cwd=MANAGE.parent, stdout=PIPE
    )
    try:
        assert process.stdout is not None
        assert await process.stdout.readline() == b"running\n"
        process.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(process.wait(), 10) == 128 + signal.SIGTERM
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
