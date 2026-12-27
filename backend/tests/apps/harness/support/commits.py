"""A write that is committed while its caller still waits for it."""

from __future__ import annotations

import threading


class CommitBarrier:
    """A synchronous write committed its result but has not returned it yet."""

    def __init__(self) -> None:
        self.committed = threading.Event()
        self.release = threading.Event()

    def wait_after_commit(self) -> None:
        self.committed.set()
        if not self.release.wait(5):
            raise RuntimeError("Test did not release committed write")
