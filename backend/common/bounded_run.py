"""Run the main coroutine of a process so that the process ends with it.

``asyncio.run`` cancels what the main coroutine left behind and waits for it without
a limit. A task that tidies up at a service that is gone then keeps the process until
Docker or systemd kills it, and the shutdown of the host with it.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Coroutine
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

#: How long tasks that are left over get to end once they are cancelled.
LEFTOVER_SECONDS = 5.0


def run_bounded(
    main: Coroutine[Any, Any, None], *, leftover_seconds: float = LEFTOVER_SECONDS
) -> None:
    """Run *main* like ``asyncio.run``, but end the process if tasks outlast it.

    The exit status then tells how *main* itself ended.
    """
    with asyncio.Runner() as runner:
        try:
            runner.run(main)
        except BaseException:
            _end_leftovers(runner, leftover_seconds, status=1)
            raise
        _end_leftovers(runner, leftover_seconds, status=0)


def _end_leftovers(runner: asyncio.Runner, seconds: float, *, status: int) -> None:
    left = runner.run(_cancel_leftovers(seconds))
    if not left:
        return
    logger.error(
        "process_ended_with_work_left",
        tasks=left,
        exc_info=status != 0,
        secret_safe=True,
    )
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)


async def _cancel_leftovers(seconds: float) -> list[str]:
    """Cancel every other task; return the names of those still there in the end."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    asked: set[asyncio.Task[Any]] = set()
    while left := asyncio.all_tasks() - {asyncio.current_task()}:
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        # Their clean-up may begin new ones.
        for task in left - asked:
            task.cancel()
        asked |= left
        await asyncio.wait(left, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
    return sorted(task.get_name() for task in left)
