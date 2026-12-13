"""Waiting in synchronous tests for state another thread or process owns."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


def wait_until(
    predicate: Callable[[], object], *, timeout: float = 5.0, interval: float = 0.01
) -> bool:
    """Whether *predicate* holds within *timeout*, checked every *interval* seconds.

    For tests without an event loop (threads, subprocesses, the database); async
    tests wait with ``poll_until`` in the harness helpers or an event.
    """
    deadline = time.monotonic() + timeout
    pause = threading.Event()
    while not predicate():
        if time.monotonic() > deadline:
            return False
        pause.wait(interval)
    return True
