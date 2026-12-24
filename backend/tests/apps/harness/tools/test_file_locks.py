"""Path locks of the file tools."""

from __future__ import annotations

import asyncio
import gc

from apps.harness.tools import file_locks
from apps.harness.tools.file_locks import get_lock


def test_file_locks_fold_case_only_for_case_insensitive_guests() -> None:
    """Windows paths differing in case share one read-modify-write lock."""
    upper = get_lock("/workspace/A.txt")
    assert upper is not get_lock("/workspace/a.txt")
    folded = get_lock("/workspace/B.txt", case_sensitive=False)
    assert folded is get_lock("/workspace/b.txt", case_sensitive=False)


async def test_a_lock_is_shared_while_in_use_and_forgotten_afterwards() -> None:
    """Calls on one path run one after another; nothing stays behind."""
    order: list[str] = []

    async def edit(name: str) -> None:
        async with get_lock("/workspace/shared.txt"):
            order.append(f"{name} starts")
            gc.collect()
            await asyncio.sleep(0)
            order.append(f"{name} ends")

    await asyncio.gather(edit("a"), edit("b"), edit("c"))
    assert order == [
        f"{name} {step}" for name in ("a", "b", "c") for step in ("starts", "ends")
    ]
    gc.collect()
    assert "/workspace/shared.txt" not in file_locks._locks
