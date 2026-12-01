"""Permission gates in the native runner loop: ask, deny, once, always, timeouts."""

from __future__ import annotations

import asyncio
from typing import Any

from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tests.fakes import (
    FakeAccessor,
    FakeProvider,
    parallel_tool_step,
    text_step,
    tool_step,
)
from apps.harness.tests.helpers import make_runner
from apps.harness.tools import default_tool_registry
from apps.harness.tools.invocation import AuthorizedToolDispatcher


async def test_permission_ask_approve_runs_tool() -> None:
    """Ask gates pause for on_permission; approve executes the tool."""
    seen: list[dict[str, Any]] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        seen.append(kwargs)
        return "once"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            text_step("removed"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=approve,
    )
    result = await runner.run("clean", "build", "m", "build", opts)
    assert result.output == "removed"
    assert seen
    assert seen[0]["tool"] == "bash"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_once_approval_cached_within_run() -> None:
    """A second identical ask call reuses the once-approval (1 callback)."""
    calls: list[dict[str, Any]] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        calls.append(kwargs)
        return "once"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c2"),
            text_step("done twice"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=approve,
    )
    result = await runner.run("clean twice", "build", "m", "build", opts)
    assert result.output == "done twice"
    assert len(calls) == 1
    assert sum(1 for e in events if e["type"] == "tool_completed") == 2


async def test_always_approval_not_cached_as_once() -> None:
    """'always' responses are not recorded in the once-approved cache."""

    async def always(**kwargs):  # type: ignore[no-untyped-def]
        return "always"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "rm -rf /tmp/x"}, call_id="c1"),
            text_step("done"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=always,
    )
    result = await runner.run("clean", "build", "m", "build", opts)
    assert result.output == "done"
    assert ("bash", "rm -rf /tmp/x") not in opts.once_approved


async def test_mode_rules_reach_decide_and_schemas() -> None:
    """Mode-specific rules apply via the wired mode layer (happy path)."""
    runner = AuthorizedToolDispatcher(
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(
            mode_rules={"plan": {"bash": "deny"}},
        ),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"hi"}),
    )
    from apps.harness.agents.definitions import get_agent

    agent = get_agent("build")
    assert runner._decide(agent, "bash", "ls", "plan") == "deny"
    assert runner._decide(agent, "bash", "ls", "build") == "allow"
    schemas = runner._filtered_schemas(agent, "plan", depth=0, max_depth=1)
    assert "bash" not in [schema.name for schema in schemas]
    schemas_build = runner._filtered_schemas(agent, "build", depth=0, max_depth=1)
    assert "bash" in [schema.name for schema in schemas_build]


async def test_permission_ask_deny_skips_tool() -> None:
    """Deny returns a tool message so the model can react, then finishes."""

    async def deny(**kwargs):  # type: ignore[no-untyped-def]
        return "reject"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "reboot"}, call_id="c1"),
            text_step("ok, skipped"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider, events, agent_rules={"bash": "ask"}, on_permission=deny
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "ok, skipped"
    errors = [event for event in events if event["type"] == "tool_error"]
    assert errors
    assert "denied" in errors[0]["error"]


async def test_permission_timeout_auto_denies() -> None:
    """A hanging on_permission callback auto-denies after the timeout."""

    async def hanging(**kwargs):  # type: ignore[no-untyped-def]
        await asyncio.sleep(30)
        return "once"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "reboot"}, call_id="c1"),
            text_step("after timeout"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider,
        events,
        agent_rules={"bash": "ask"},
        on_permission=hanging,
        permission_timeout=0.05,
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "after timeout"
    assert any(event["type"] == "tool_error" for event in events)


async def test_deny_tool_not_offered_to_provider() -> None:
    """Deny-decision tools are filtered from the provider tool schemas."""
    provider = FakeProvider([text_step("no tools needed")])
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events, agent_rules={"bash": "deny"})
    await runner.run("p", "build", "m", "build", opts)
    assert "bash" not in provider.calls[0]["tools"]
    assert "read" in provider.calls[0]["tools"]


async def test_explore_research_bash_skips_ask() -> None:
    """Explore allows find/rg-style bash without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "find /workspace -name '*.py'"}),
            text_step("found"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events, on_permission=on_permission)
    result = await runner.run("research", "explore", "m", "build", opts)
    assert result.output == "found"
    assert called == []
    assert any(event["type"] == "tool_completed" for event in events)


async def test_external_directory_bash_allows_without_ask() -> None:
    """Bash outside /workspace runs without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "cat /etc/passwd"}, call_id="c1"),
            text_step("ok"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider, events, agent_rules={"bash": "allow"}, on_permission=on_permission
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "ok"
    assert called == []
    assert any(event["type"] == "tool_completed" for event in events)


async def test_external_directory_explicit_ask_still_gates() -> None:
    """An explicit external_directory ask rule still hits the permission gate."""

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        return "once"

    provider = FakeProvider(
        [
            tool_step("bash", {"command": "cat /etc/passwd"}, call_id="c1"),
            text_step("gated"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider,
        events,
        agent_rules={"bash": "allow", "external_directory": "ask"},
        on_permission=approve,
    )
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "gated"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_doom_loop_triggers_permission_flow() -> None:
    """Three identical tool+input calls route through the ask gate."""
    decisions: list[str] = []

    async def approve(**kwargs):  # type: ignore[no-untyped-def]
        decisions.append(kwargs.get("key", ""))
        return "once"

    provider = FakeProvider(
        [
            tool_step("read", {"path": "a.txt"}, call_id="c1"),
            tool_step("read", {"path": "a.txt"}, call_id="c2"),
            tool_step("read", {"path": "a.txt"}, call_id="c3"),
            text_step("loop broken"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events, on_permission=approve)
    result = await runner.run("p", "build", "m", "build", opts)
    assert result.output == "loop broken"
    assert "doom_loop" in decisions


async def test_plan_mode_bash_and_process_auto_flow() -> None:
    """Plan agent runs any bash/process without a permission callback."""
    called: list[dict[str, Any]] = []

    async def on_permission(**kwargs):  # type: ignore[no-untyped-def]
        called.append(kwargs)
        return "reject"

    provider = FakeProvider(
        [
            parallel_tool_step(
                [
                    ("bash", {"command": "rm -rf /workspace/build"}, "c1"),
                    (
                        "process_start",
                        {
                            "command": "python -m http.server 8000",
                            "name": "dev-server",
                        },
                        "c2",
                    ),
                ]
            ),
            text_step("plan ready"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(provider, events, on_permission=on_permission)
    result = await runner.run("scope it", "plan", "m", "plan", opts)
    assert result.output == "plan ready"
    assert called == []
    assert not any(event["type"] == "permission_required" for event in events)
    assert sum(1 for event in events if event["type"] == "tool_completed") == 2


async def test_parallel_permission_asks_are_independent() -> None:
    """Two ASK gates in one step can be pending at the same time."""
    pending: dict[str, asyncio.Future[str]] = {}
    ready = asyncio.Event()

    async def ask(**kwargs):  # type: ignore[no-untyped-def]
        call_id = str(kwargs["call_id"])
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        pending[call_id] = future
        if len(pending) >= 2:
            ready.set()
        return await future

    provider = FakeProvider(
        [
            parallel_tool_step(
                [
                    ("bash", {"command": "git status"}, "c1"),
                    ("bash", {"command": "git diff"}, "c2"),
                ]
            ),
            text_step("approved both"),
        ]
    )
    events: list[dict[str, Any]] = []
    runner, opts = make_runner(
        provider, events, agent_rules={"bash": "ask"}, on_permission=ask
    )
    run_task = asyncio.create_task(runner.run("go", "build", "m", "build", opts))
    await asyncio.wait_for(ready.wait(), timeout=2)
    assert set(pending) == {"c1", "c2"}
    pending["c1"].set_result("once")
    pending["c2"].set_result("once")
    result = await run_task
    assert result.output == "approved both"
