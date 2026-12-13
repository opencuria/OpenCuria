"""The lifecycle operation that owns the effect running in this context."""

from __future__ import annotations

import asyncio
import contextvars

from src.operations.context import active_operation, current_operation_id


def test_no_operation_is_active_by_default():
    assert contextvars.copy_context().run(current_operation_id) is None


def test_the_bound_operation_id_is_read_within_its_context():
    def bound() -> str | None:
        active_operation.set({"operation_id": "op-1", "attempt": 2})
        return current_operation_id()

    assert contextvars.copy_context().run(bound) == "op-1"
    assert current_operation_id() is None


def test_a_binding_without_an_operation_id_reads_as_none():
    def bound() -> str | None:
        active_operation.set({"attempt": 1})
        return current_operation_id()

    assert contextvars.copy_context().run(bound) is None


async def test_concurrent_tasks_keep_their_own_operation():
    async def run(operation_id: str) -> str | None:
        active_operation.set({"operation_id": operation_id})
        await asyncio.sleep(0)
        return current_operation_id()

    assert await asyncio.gather(run("a"), run("b")) == ["a", "b"]
