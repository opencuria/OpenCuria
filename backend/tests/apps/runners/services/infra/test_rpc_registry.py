"""Pending Git and process waiters: ownership and one-time, thread-safe resolution."""

from __future__ import annotations

import asyncio
import threading

from structlog.testing import capture_logs

from apps.runners.services.infra.rpc_registry import (
    PendingGitRequest,
    PendingProcessRequest,
    RpcRegistryService,
)
from common.generated.realtime_runner import HARNESS_PROCESS_LIST_RESULT, JsonObject


def _git(registry: RpcRegistryService, request_id: str) -> asyncio.Future[JsonObject]:
    future = asyncio.get_running_loop().create_future()
    registry.git_pending[request_id] = PendingGitRequest(future, "w-1", "status")
    return future


def _process(
    registry: RpcRegistryService, request_id: str
) -> asyncio.Future[JsonObject]:
    future = asyncio.get_running_loop().create_future()
    registry.process_pending[request_id] = PendingProcessRequest(
        future, "w-1", HARNESS_PROCESS_LIST_RESULT, "r-1"
    )
    return future


async def test_only_live_waiters_of_the_same_kind_are_owned():
    registry = RpcRegistryService()
    _git(registry, "g")
    done = _process(registry, "p")
    assert registry.owns_request("git", "g")
    assert not registry.owns_request("process", "g")
    assert not registry.owns_request("git", "unknown")
    assert registry.owns_request("process", "p")
    done.set_result({})
    assert not registry.owns_request("process", "p")


async def test_a_git_reply_resolves_its_waiter_once():
    registry = RpcRegistryService()
    future = _git(registry, "g")
    assert registry.resolve_git_future("g", {"ok": True})
    assert await future == {"ok": True}
    with capture_logs() as logs:
        assert not registry.resolve_git_future("g", {"ok": False})
        assert not registry.resolve_git_future("other", {"ok": False})
    assert [entry["event"] for entry in logs] == ["git_reply_unknown_request"] * 2
    assert future.result() == {"ok": True}


async def test_a_process_reply_resolves_its_waiter_once():
    registry = RpcRegistryService()
    future = _process(registry, "p")
    assert registry.resolve_process_future("p", {"processes": []})
    assert await future == {"processes": []}
    with capture_logs() as logs:
        assert not registry.resolve_process_future("p", {"processes": [1]})
        assert not registry.resolve_process_future("other", {})
    assert [entry["request_id"] for entry in logs] == ["p", "other"]
    assert future.result() == {"processes": []}


async def test_a_cancelled_waiter_takes_no_reply():
    registry = RpcRegistryService()
    future = _git(registry, "g")
    future.cancel()
    assert not registry.owns_request("git", "g")
    assert not registry.resolve_git_future("g", {"ok": True})


class _ThreadRecordingFuture(asyncio.Future[JsonObject]):
    """Remembers the thread that set its result."""

    thread: int | None = None

    def set_result(self, result: JsonObject, /) -> None:
        self.thread = threading.get_ident()
        super().set_result(result)


async def test_replies_from_worker_threads_resolve_on_the_waiters_loop():
    registry = RpcRegistryService()
    loop = asyncio.get_running_loop()
    git = _ThreadRecordingFuture(loop=loop)
    process = _ThreadRecordingFuture(loop=loop)
    registry.git_pending["g"] = PendingGitRequest(git, "w-1", "status")
    registry.process_pending["p"] = PendingProcessRequest(
        process, "w-1", HARNESS_PROCESS_LIST_RESULT, "r-1"
    )
    assert await asyncio.to_thread(registry.resolve_git_future, "g", {"n": 1})
    assert await asyncio.to_thread(registry.resolve_process_future, "p", {"n": 2})
    assert await asyncio.wait_for(git, 1) == {"n": 1}
    assert await asyncio.wait_for(process, 1) == {"n": 2}
    assert git.thread == process.thread == threading.get_ident()
