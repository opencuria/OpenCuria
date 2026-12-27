"""Tests for runs that leave a worker together or not at all."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from apps.harness.contracts.handover import PauseLevel
from apps.harness.runs.run_tree import DepartingRun, RunTree, TreeBrokenError


def _run() -> DepartingRun:
    return DepartingRun(uuid.uuid4(), uuid.uuid4(), {"state": 1})


class Store:
    """The database: says when the runs of a tree are the next worker's."""

    def __init__(self) -> None:
        self.stored: list[DepartingRun] = []
        self.entered = asyncio.Event()
        self.commit = asyncio.Event()
        self.commit.set()
        self.returned = asyncio.Event()
        self.returned.set()
        self.error: Exception | None = None

    async def __call__(self, runs, gone) -> None:
        self.entered.set()
        await self.commit.wait()
        if self.error is not None:
            raise self.error
        self.stored = runs
        gone()
        await self.returned.wait()


@pytest.fixture
def tree() -> RunTree:
    """A root and its subagent, both paused."""
    tree = RunTree()
    tree.enter("root")
    tree.enter("child")
    tree.gate.request(PauseLevel.SAFE_POINT)
    tree.gate.end()
    tree.gate.end()
    assert tree.gate.leaving
    # Unwinding, both hold the gate again.
    tree.gate.begin()
    tree.gate.begin()
    return tree


async def test_a_tree_leaves_once_everybody_handed_in(tree):
    store, root, child = Store(), _run(), _run()
    leaving = asyncio.create_task(tree.depart("root", root, store))
    await asyncio.sleep(0)
    assert not store.entered.is_set()
    await asyncio.wait_for(tree.depart("child", child, None), 1)
    await leaving
    assert store.stored == [root, child]
    assert tree.departed
    tree.leave("child")
    tree.leave("root")
    tree.leave("root")
    await asyncio.wait_for(tree.wait_ended(), 1)


async def test_nobody_leaves_when_a_subagent_ended_instead(tree):
    store = Store()
    root = asyncio.create_task(tree.depart("root", _run(), store))
    await asyncio.sleep(0)
    tree.leave("child")
    with pytest.raises(TreeBrokenError):
        await root
    assert not store.entered.is_set()
    assert not tree.departed


async def test_a_stopped_subagent_keeps_the_tree_here(tree):
    store = Store()
    child = asyncio.create_task(tree.depart("child", _run(), None))
    await asyncio.sleep(0)
    child.cancel()
    with pytest.raises(asyncio.CancelledError):
        await child
    with pytest.raises(TreeBrokenError):
        await tree.depart("root", _run(), store)
    assert not store.entered.is_set()


async def test_a_stop_while_the_tree_is_stored_waits_for_the_outcome(tree):
    """Stored is stored: whoever stops the run finds it at its next owner."""
    store = Store()
    store.commit.clear()
    child = asyncio.create_task(tree.depart("child", _run(), None))
    root = asyncio.create_task(tree.depart("root", _run(), store))
    await store.entered.wait()
    child.cancel()
    await asyncio.sleep(0)
    assert not child.done()
    store.commit.set()
    await asyncio.gather(child, root)
    assert tree.departed


async def test_a_stop_after_the_commit_changes_nothing(tree):
    store = Store()
    store.returned.clear()
    child = asyncio.create_task(tree.depart("child", _run(), None))
    root = asyncio.create_task(tree.depart("root", _run(), store))
    await child
    root.cancel()
    await root
    assert tree.departed


async def test_a_tree_that_cannot_be_stored_stays_here(tree):
    store = Store()
    store.error = RuntimeError("no database")
    child = asyncio.create_task(tree.depart("child", _run(), None))
    with pytest.raises(RuntimeError, match="no database"):
        await tree.depart("root", _run(), store)
    with pytest.raises(TreeBrokenError):
        await child
    assert not tree.departed


async def test_a_stop_that_the_database_overtook_ends_the_run_here(tree):
    """The subagent was stopped while the root failed to store the tree."""
    store = Store()
    store.commit.clear()
    store.error = RuntimeError("no database")
    child = asyncio.create_task(tree.depart("child", _run(), None))
    root = asyncio.create_task(tree.depart("root", _run(), store))
    await store.entered.wait()
    child.cancel()
    await asyncio.sleep(0)
    store.commit.set()
    with pytest.raises(asyncio.CancelledError):
        await child
    with pytest.raises(RuntimeError):
        await root
