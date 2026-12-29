"""Fenced writes: only the current owner of something changes what belongs to it.

Two processes can believe that they own the same thing, for example when one was
frozen, declared dead and woke up again. Whoever writes for an owner enters its
fence first. Every write then holds the fence in the transaction of the write:
it locks what tells the owner and compares. So a write either commits before the
ownership moves or fails; it never lands afterwards.

The fence belongs to the context (a contextvar): tasks and ``sync_to_async``
threads inherit it, detached work gets it passed, and code that writes for no
owner (API requests, tests) has none and writes unfenced.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

from django.db import transaction


class WriteFence(Protocol):
    """One owner's authority to write."""

    def hold(self) -> None:
        """Keep the ownership until the current transaction ends, or raise."""
        ...


_fence: ContextVar[WriteFence | None] = ContextVar("write_fence", default=None)


@contextmanager
def write_fence(fence: WriteFence | None) -> Generator[None]:
    """Fence every write of this context and of the tasks it starts."""
    reset = _fence.set(fence)
    try:
        yield
    finally:
        _fence.reset(reset)


def current_write_fence() -> WriteFence | None:
    """Return the fence of this context, to pass it to detached work."""
    return _fence.get()


def hold_write_fence() -> None:
    """Hold this context's fence; call it in the transaction of the write."""
    fence = _fence.get()
    if fence is not None:
        fence.hold()


@contextmanager
def fenced_write() -> Generator[None]:
    """Run a write in one transaction with the check of its owner.

    Also usable as a decorator. Without a fence it adds nothing.
    """
    if _fence.get() is None:
        yield
        return
    with transaction.atomic():
        hold_write_fence()
        yield
