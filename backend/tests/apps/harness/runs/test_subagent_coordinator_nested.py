"""Real three-level lifecycle regressions with event-controlled provider waits."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.providers.base import Delta
from apps.harness.runs import cancellation as service_module
from apps.harness.runs.subagent_coordinator import SubagentCoordinator
from common.generated.realtime_frontend import ServerEvent
from tests.apps.harness.support.fakes import FakeProvider
from tests.apps.harness.support.helpers import record_calls
from tests.apps.harness.support.subagents import (
    TIMEOUT,
    NestedProvider,
    assert_tree_settled,
    assert_user_abort,
    assistant_for,
    checkpoint,
    children,
    finish,
    frontend_emitter,
    recording_service,
    run_task,
    start,
    subagent_session,
    task_parts,
    tree,
)
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)


class ParallelTreeProvider(FakeProvider):
    """Root delegates to a child and a sibling; the child delegates once more."""

    def __init__(self) -> None:
        super().__init__([])
        self.entered = {
            name: asyncio.Event() for name in ("child", "sibling", "grandchild")
        }
        self.release = asyncio.Event()

    async def chat_stream(self, model, messages, tools, opts=None):
        prompt = next(m.content for m in reversed(messages) if m.role == "user")
        if prompt in ("sibling", "grandchild"):
            self.entered[prompt].set()
            await self.release.wait()
            yield Delta(text=f"{prompt} finished")
            return
        if prompt == "child":
            self.entered["child"].set()
        if any(m.role == "tool" for m in messages):
            yield Delta(text=f"{prompt} continued")
            return
        targets = ("child", "sibling") if prompt == "parent" else ("grandchild",)
        yield Delta(
            tool_calls=tuple(
                {
                    "index": index,
                    "id": f"call-{name}",
                    "name": "task",
                    "arguments": json.dumps(
                        {
                            "description": name,
                            "prompt": name,
                            "subagent_type": "general",
                        }
                    ),
                }
                for index, name in enumerate(targets)
            )
        )


@pytest.mark.parametrize("agent", ["general", "explore"])
@pytest.mark.parametrize("failure", ["cancel", "provider-error"])
async def test_independent_grandchild_failure_keeps_both_ancestors_running(
    harness_workspace, agent, failure, monkeypatch
) -> None:
    """A failed leaf supplies its real resume ID without aborting ancestors."""
    delegations = record_calls(SubagentCoordinator, "run_tool", monkeypatch)
    provider = NestedProvider(agent, failure=failure == "provider-error")
    service, runs, _ = recording_service(provider)
    root = await subagent_session(harness_workspace)
    assistant, root_task = await start(service, root)
    await checkpoint(provider.grandchild_entered)
    sessions = tree(root)
    grandchild = sessions[-1]
    leaf_task = run_task(service, grandchild)
    if failure == "cancel":
        leaf_task.cancel()
    else:
        provider.release.set()
    await finish(root_task)
    failed = assistant_for(grandchild)
    expected = (
        "Run interrupted unexpectedly"
        if failure == "cancel"
        else "grandchild provider failed"
    )
    assert (failed.finish, failed.error) == ("error", expected)
    output = next(m for m in provider.histories["child"][-1] if m.role == "tool")
    assert output.tool_call_id == "call-grandchild"
    assert f"task_id: {grandchild.id}" in output.content
    assert expected in output.content
    assert 'state="completed"' not in output.content
    for session, prompt in zip(sessions[:2], ("parent", "child"), strict=True):
        message = assistant_for(session)
        assert (message.finish, message.content) == ("stop", f"{prompt} continued")
        for kind in ("tool", "subtask"):
            assert [p.state for p in task_parts(session, kind)] == [
                "completed" if session.id == root.id else "error"
            ]
    assistant.refresh_from_db()
    assert assistant.finish == "stop"
    assert [options.depth for options in runs] == [0, 1, 2]
    # The coordinator spawned the child for the root and the leaf for the child.
    assert [call["parent"].id for _, call in delegations] == [
        session.id for session in sessions[:2]
    ]
    assert [options.max_depth for options in runs] == [2, 2, 2]
    assert grandchild.agent_name == agent
    assert_tree_settled(service, sessions)


async def test_root_abort_covers_grandchild_admitted_after_descendant_snapshot(
    harness_workspace, monkeypatch
) -> None:
    """An outdated traversal cannot lose user provenance on a newly admitted leaf."""
    provider = NestedProvider()
    provider.spawn.clear()
    service, _, _ = recording_service(provider)
    root = await subagent_session(harness_workspace)
    admitted = asyncio.Event()
    release_snapshot = asyncio.Event()
    original_history = service.history.build
    original_adapter = service_module.sync_to_async
    descendant_query = service.sessions.list_descendant_ids
    snapshots = []

    async def history(session, **kwargs):
        if session.parent_id and session.parent_id != root.id:
            admitted.set()
            await asyncio.Event().wait()
        return await original_history(session, **kwargs)

    def adapter(func, *args, **kwargs):
        wrapped = original_adapter(func, *args, **kwargs)
        if func != descendant_query:
            return wrapped

        async def snapshot_then_admit(session_id):
            snapshot = await wrapped(session_id)
            if session_id == root.id and not snapshots:
                snapshots.append(snapshot)
                provider.spawn.set()
                # Run on the event loop, never block the sync DB worker thread.
                await checkpoint(admitted)
                await checkpoint(release_snapshot)
            return snapshot

        return snapshot_then_admit

    monkeypatch.setattr(service.history, "build", history)
    assistant, root_task = await start(service, root)
    await checkpoint(provider.child_entered)
    child = children(root)[0]
    assert all(service.run_registry.get(str(s.id)) is not None for s in (root, child))
    monkeypatch.setattr(service_module, "sync_to_async", adapter)
    abort = asyncio.create_task(service.abort_run(root.id))
    await checkpoint(admitted)
    sessions = tree(root)
    assert set(snapshots[0]) == {root.id, child.id}
    assert sessions[-1].id not in snapshots[0]
    assert service.run_registry.get_admission(str(sessions[-1].id)) is not None
    assert not provider.grandchild_entered.is_set()
    release_snapshot.set()
    await finish(abort)
    assert root_task.done()
    assistant.refresh_from_db()
    assert (assistant.finish, assistant.error) == ("aborted", "aborted by user")
    assert_user_abort(service, sessions)


async def test_root_stop_ends_parallel_children_and_grandchild(
    harness_workspace,
) -> None:
    """One root stop ends every live descendant, including a nested leaf."""
    provider = ParallelTreeProvider()
    service, _, _ = recording_service(provider)
    events: list[dict[str, Any]] = []
    original_emit = frontend_emitter(service)

    async def emit(event: ServerEvent[Any], data: dict[str, Any]) -> None:
        events.append({"event": event, **data})
        await original_emit(event, data)

    service._emit = emit
    root = await subagent_session(harness_workspace)
    assistant, root_task = await start(service, root)
    for name in ("child", "sibling", "grandchild"):
        await checkpoint(provider.entered[name])
    rows = children(root)
    child = next(row for row in rows if row.title == "child")
    sibling = next(row for row in rows if row.title == "sibling")
    grandchild = children(child)[0]
    sessions = [root, child, sibling, grandchild]
    await asyncio.wait_for(service.abort_run(root.id), TIMEOUT)
    assert root_task.done()
    assert not provider.release.is_set()
    assert not any(run.task for run in service.run_registry.records.values())
    assistant.refresh_from_db()
    assert (assistant.finish, assistant.error) == ("aborted", "aborted by user")
    assert_user_abort(service, sessions)
    finished = [e for e in events if e["event"] == "harness.subtask_finished"]
    assert len(finished) == 3
    assert {e["status"] for e in finished} == {"aborted"}
    assert all(str(row.id) not in service.run_registry.records for row in sessions)


async def test_subagents_act_for_whoever_started_the_run(harness_workspace) -> None:
    """In a shared chat that need not be the member who started the chat."""
    member = await sync_to_async(create_member)(harness_workspace.organization)
    provider = NestedProvider()
    provider.release.set()
    service, _, _ = recording_service(provider)
    root = await subagent_session(harness_workspace)
    root.created_by_id = harness_workspace.created_by_id
    await sync_to_async(root.save)()
    await service.start_run(root, "parent", StartRunOptions(user_id=member.id))
    await finish(run_task(service, root))
    runs = await sync_to_async(
        lambda: list(
            HarnessRun.objects.filter(session__in=tree(root)).values_list(
                "initiated_by_id", flat=True
            )
        )
    )()
    assert runs == [member.id] * 3
