"""Real Redis transport tests, including an independent execution process."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from common import runner_reply_relay
from common.correlation_ids import PROCESS_ID, new_correlation_id
from common.runner_reply_relay import (
    ReplyData,
    ReplyDelivery,
    ReplyRouting,
    RunnerReplyRelay,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]

OUTPUT = "workspace:stream_output"
CHUNK = "harness:read_file_chunk"
GIT = "git:operation_result"
EXEC = "harness:exec_wait_result"

Dispatch = Callable[[str, ReplyData, str], Awaitable[ReplyDelivery]]


class Peer:
    """One process's relay and what it heard."""

    def __init__(
        self,
        url: str,
        name: str,
        *,
        dispatch: Dispatch | None = None,
        timeout: float = 2,
    ) -> None:
        self.dispatch = AsyncMock(side_effect=dispatch, return_value=None)
        if dispatch is None:
            self.dispatch.return_value = ReplyDelivery.ACCEPTED
        self.changed = asyncio.Queue[str]()
        self.interrupted = asyncio.Event()
        self.relay = RunnerReplyRelay(
            url,
            ReplyRouting(
                events=frozenset({OUTPUT, CHUNK, GIT, EXEC}),
                dispatch=self.dispatch,
                runner_changed=self.changed.put_nowait,
                interrupted=self.interrupted.set,
            ),
            process_id=name,
            timeout=timeout,
        )

    async def forward(self, owner: str, event: str = OUTPUT) -> ReplyDelivery:
        """Hand a reply of a stream of *owner* to its process."""
        data: ReplyData = {"connection_id": new_correlation_id(owner), "data": "YQ=="}
        return await self.relay.forward(event, data, "runner")


@asynccontextmanager
async def started(*peers: Peer) -> AsyncGenerator[None]:
    try:
        for peer in peers:
            await peer.relay.start()
        yield
    finally:
        for peer in peers:
            await peer.relay.stop()


async def test_chunks_cross_process_without_persistence(relay_redis):
    url, redis = relay_redis
    script = r"""
import asyncio, sys
from common.runner_reply_relay import ReplyDelivery, ReplyRouting, RunnerReplyRelay
async def main():
    async def dispatch(event, data, runner):
        whole = data.get("content") == "x" * (256 * 1024)
        if runner == "trusted" and whole:
            return ReplyDelivery.ACCEPTED
        return ReplyDelivery.CLOSED
    routing = ReplyRouting(
        events=frozenset({"harness:read_file_chunk"}), dispatch=dispatch,
        runner_changed=lambda runner: None, interrupted=lambda: None)
    relay = RunnerReplyRelay(sys.argv[1], routing, process_id="worker")
    await relay.start()
    sys.stdout.write("ready\n"); sys.stdout.flush()
    await asyncio.to_thread(sys.stdin.readline)
    await relay.stop()
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        url,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=BACKEND_DIR,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    api = Peer(url, "api")
    payload: ReplyData = {
        "request_id": new_correlation_id("worker"),
        "content": "x" * (256 * 1024),
    }
    try:
        async with started(api):
            assert await asyncio.wait_for(process.stdout.readline(), 10) == b"ready\n"
            for runner, delivery in (
                ("trusted", ReplyDelivery.ACCEPTED),
                ("foreign", ReplyDelivery.CLOSED),
            ):
                assert await api.relay.forward(CHUNK, payload, runner) is delivery
            assert await redis.keys("*") == []
    finally:
        process.stdin.write(b"stop\n")
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await process.wait()
        assert process.returncode == 0, (await process.stderr.read()).decode()


@pytest.mark.parametrize("delivery", list(ReplyDelivery))
async def test_a_reply_reaches_its_owner_alone_whose_answer_counts(
    relay_redis, delivery
):
    url, _ = relay_redis
    api, worker, other = Peer(url, "api"), Peer(url, "worker"), Peer(url, "other")
    worker.dispatch.return_value = delivery
    data: ReplyData = {"connection_id": new_correlation_id("worker"), "data": "YQ=="}
    async with started(api, worker, other):
        assert await api.relay.forward(OUTPUT, data, "runner") is delivery
    worker.dispatch.assert_awaited_once_with(OUTPUT, data, "runner")
    other.dispatch.assert_not_awaited()
    api.dispatch.assert_not_awaited()


async def test_nobody_but_the_owner_says_that_a_reply_is_not_wanted(relay_redis):
    url, _ = relay_redis
    api, worker = Peer(url, "api"), Peer(url, "worker")
    # Not started yet: nothing is known.
    assert await api.forward("worker") is ReplyDelivery.RETRY
    async with started(api):
        assert await api.forward("worker") is ReplyDelivery.RETRY
        # An id that names no process belongs to a release before 1.0.
        old: ReplyData = {"connection_id": uuid.uuid4().hex}
        assert await api.relay.forward(OUTPUT, old, "runner") is ReplyDelivery.CLOSED
        async with started(worker):
            assert await api.forward("worker") is ReplyDelivery.ACCEPTED
            assert await api.forward("worker", "unrecognized") is ReplyDelivery.RETRY
        assert await api.forward("worker") is ReplyDelivery.RETRY
    assert await api.forward("worker") is ReplyDelivery.RETRY


async def test_a_consumer_that_fails_or_is_slow_loses_nothing(relay_redis):
    url, _ = relay_redis

    async def fail(*_args: object) -> ReplyDelivery:
        raise OSError("no database")

    async def hang(*_args: object) -> ReplyDelivery:
        await asyncio.Event().wait()
        raise AssertionError

    api = Peer(url, "api", timeout=0.3)
    failing, slow = (
        Peer(url, "failing", dispatch=fail),
        Peer(url, "slow", dispatch=hang),
    )
    async with started(api, failing, slow):
        assert await api.forward("failing") is ReplyDelivery.RETRY
        assert await api.forward("slow") is ReplyDelivery.RETRY
        # A stream that waits for its consumer holds up no other one.
        assert await api.forward("failing") is ReplyDelivery.RETRY


async def test_the_other_processes_hear_of_a_runner_once(relay_redis):
    url, _ = relay_redis
    api, worker = Peer(url, "api"), Peer(url, "worker")
    await api.relay.announce_runner("too-early")
    async with started(api, worker):
        await api.relay.announce_runner("runner")
        assert await asyncio.wait_for(worker.changed.get(), 1) == "runner"
        assert await api.forward("worker") is ReplyDelivery.ACCEPTED
        assert worker.changed.empty()
        assert api.changed.empty()


async def test_the_other_processes_hear_that_messages_may_be_lost(relay_redis):
    """The process a runner is connected to missed requests to it."""
    url, _ = relay_redis
    api, worker = Peer(url, "api"), Peer(url, "worker")
    await api.relay.announce_loss()
    async with started(api, worker):
        await api.relay.announce_loss()
        await asyncio.wait_for(worker.interrupted.wait(), 1)
        assert not api.interrupted.is_set()
        assert worker.changed.empty()


async def test_shutdown_wakes_whoever_waits_for_an_answer(relay_redis):
    url, _ = relay_redis
    asked = asyncio.Event()

    async def hang(*_args: object) -> ReplyDelivery:
        asked.set()
        await asyncio.Event().wait()
        raise AssertionError

    api, worker = Peer(url, "api", timeout=30), Peer(url, "worker", dispatch=hang)
    async with started(api, worker):
        waiting = asyncio.create_task(api.forward("worker"))
        await asyncio.wait_for(asked.wait(), 1)
        await api.relay.stop()
        assert await asyncio.wait_for(waiting, 1) is ReplyDelivery.RETRY
    with pytest.raises(RuntimeError, match="cannot be restarted"):
        await api.relay.start()


async def test_a_restart_of_redis_is_noticed_and_overcome(
    redis_server, relay_redis, monkeypatch
):
    """Messages of the meantime are gone: every process repeats what is open."""
    monkeypatch.setattr(runner_reply_relay, "RECONNECT_DELAY", 0.05)
    url, _ = relay_redis
    asked = asyncio.Event()

    async def hang_once(*_args: object) -> ReplyDelivery:
        if not asked.is_set():
            asked.set()
            await asyncio.Event().wait()
        return ReplyDelivery.ACCEPTED

    api, worker = Peer(url, "api", timeout=5), Peer(url, "worker", dispatch=hang_once)
    async with started(api, worker):
        waiting = asyncio.create_task(api.forward("worker"))
        await asyncio.wait_for(asked.wait(), 1)
        await redis_server.stop()
        assert await asyncio.wait_for(waiting, 2) is ReplyDelivery.RETRY
        assert await api.forward("worker") is ReplyDelivery.RETRY
        await api.relay.announce_runner("runner")
        assert not api.interrupted.is_set()

        await redis_server.start()
        for peer in (api, worker):
            await asyncio.wait_for(peer.interrupted.wait(), 5)
        assert await api.forward("worker") is ReplyDelivery.ACCEPTED
        assert worker.changed.empty()


async def test_messages_off_the_contract_never_dispatch(relay_redis):
    url, redis = relay_redis
    api, worker = Peer(url, "api"), Peer(url, "worker")
    mine = {"connection_id": new_correlation_id("worker")}
    reply = {"kind": "reply", "origin": "api", "runner_id": "r", "correlation": "x"}
    async with started(api, worker):
        for message in (
            "not json",
            *map(
                json.dumps,
                (
                    None,
                    [],
                    {},
                    {"kind": "reply", "origin": "api"},
                    {**reply, "event": "evil", "data": mine},
                    {**reply, "event": OUTPUT, "data": "text"},
                    {**reply, "event": OUTPUT, "data": {"connection_id": "other-1"}},
                    {**reply, "event": OUTPUT, "data": mine, "origin": 7},
                    {**reply, "event": OUTPUT, "data": mine, "runner_id": ""},
                    {**reply, "event": OUTPUT, "data": mine, "origin": "worker"},
                    {"kind": "from a later release", "origin": "api", "runner_id": "r"},
                    {"kind": "answer", "correlation": "unknown"},
                ),
            ),
        ):
            await redis.publish("opencuria:runner-replies:worker", message)
        assert await api.forward("worker") is ReplyDelivery.ACCEPTED
        assert worker.dispatch.await_count == 1


async def test_an_answer_of_a_later_release_loses_nothing(relay_redis):
    url, _ = relay_redis
    later = Mock(value="postponed")
    api, worker = Peer(url, "api"), Peer(url, "worker")
    worker.dispatch.return_value = later
    async with started(api, worker):
        assert await api.forward("worker") is ReplyDelivery.RETRY


async def test_a_remote_git_reply_passes_the_domain_checks(relay_redis, monkeypatch):
    """Acceptance means that a waiter of the workspace and operation has it."""
    from apps.runners.services import reply_routing
    from apps.runners.services.composition import RunnerService
    from apps.runners.services.infra.rpc_registry import PendingGitRequest

    url, _ = relay_redis
    workspace, runner = uuid.uuid4(), str(uuid.uuid4())
    service = RunnerService()
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    monkeypatch.setattr(
        service.ownership,
        "validate_harness_workspace_runner",
        lambda claimed_workspace, claimed_runner: (
            claimed_workspace == workspace and claimed_runner == runner
        ),
    )
    request_id = new_correlation_id()
    future = asyncio.get_running_loop().create_future()
    service.rpc_registry.git_pending[request_id] = PendingGitRequest(
        future=future, workspace_id=str(workspace), operation="repo_snapshot"
    )
    api = Peer(url, "api")
    worker = Peer(url, PROCESS_ID, dispatch=reply_routing._dispatch_local)
    payload: ReplyData = {
        "request_id": request_id,
        "workspace_id": str(workspace),
        "operation": "repo_snapshot",
        "result": {"branch": "main"},
    }
    async with started(api, worker):
        forward = api.relay.forward
        for rejected, sender in (
            ({**payload, "operation": "push"}, runner),
            (payload, str(uuid.uuid4())),
        ):
            assert await forward(GIT, rejected, sender) is ReplyDelivery.CLOSED
            assert not future.done()
        assert await forward(GIT, payload, runner) is ReplyDelivery.ACCEPTED
        assert await asyncio.wait_for(future, 1) == payload


async def test_a_remote_reply_resolves_the_accessor_that_waits(
    relay_redis, monkeypatch
):
    """An execution accessor gets its response through another process."""
    from apps.harness.access.runner_accessor import RunnerWorkspaceAccessor
    from apps.runners.services import reply_routing
    from apps.runners.services.composition import RunnerService

    url, _ = relay_redis
    workspace, runner = uuid.uuid4(), str(uuid.uuid4())
    service = RunnerService()
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    monkeypatch.setattr(
        service.ownership,
        "validate_harness_workspace_runner",
        lambda claimed_workspace, claimed_runner: (
            claimed_workspace == workspace and claimed_runner == runner
        ),
    )
    emitted: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def emit(event: object, payload: Any) -> None:
        emitted.put_nowait(dict(payload))

    accessor = RunnerWorkspaceAccessor(str(workspace), emit=emit)
    api = Peer(url, "api")
    worker = Peer(url, PROCESS_ID, dispatch=reply_routing._dispatch_local)
    async with started(api, worker):
        command = asyncio.create_task(accessor.exec_wait("echo hello"))
        request = await asyncio.wait_for(emitted.get(), 1)
        payload: ReplyData = {
            "request_id": request["request_id"],
            "workspace_id": str(workspace),
            "exit_code": 0,
            "stdout": "hello\n",
            "stderr": "",
        }
        forward = api.relay.forward
        foreign = await forward(EXEC, payload, str(uuid.uuid4()))
        assert foreign is ReplyDelivery.CLOSED
        assert not command.done()
        assert await forward(EXEC, payload, runner) is ReplyDelivery.ACCEPTED
        result = await asyncio.wait_for(command, 1)
        assert (result.stdout, result.exit_code) == ("hello\n", 0)
        # Nobody waits any more; the runner may forget it.
        assert await forward(EXEC, payload, runner) is ReplyDelivery.CLOSED
