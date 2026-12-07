"""Regression contracts for shared dispatch, stable tool ceilings and PDF input."""

from __future__ import annotations

import base64
import uuid

import pytest
from typing_extensions import override

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.session_store import CodexSessionStore, home_for
from apps.harness.engines.codex.tools import ManagedToolInvoker, ToolCallScope
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import permission_scope_matches
from apps.harness.repositories.engine_transcripts import (
    HarnessEngineRepository,
    OwnedCheckpoint,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.invocation import AuthorizedToolDispatcher, PermissionAsk
from tests.apps.harness.engines.codex.codex_fixtures import drop_event, snapshot
from tests.apps.harness.support.fakes import FakeAccessor


async def test_stable_ceiling_dispatch_uses_live_role_depth_and_policy() -> None:
    """Stored primary signatures cannot bypass role, depth or global decisions."""
    invoker = ManagedToolInvoker(default_tool_registry(), FakeAccessor(), drop_event)
    opts = RunOptions()
    signatures = invoker.schemas()
    assert issubclass(HarnessRunner, AuthorizedToolDispatcher)
    allowed = {x["name"] for x in signatures}
    requests = []

    async def permission(**kwargs):
        requests.append(kwargs)
        return "deny"

    opts.on_permission = permission
    result = await invoker.invoke(
        {
            "tool": "write",
            "callId": "primary-plan",
            "arguments": {"path": "/workspace/a", "content": "x"},
        },
        ToolCallScope(
            agent=get_agent("build"),
            mode="plan",
            opts=opts,
            model="model",
            allowed=allowed,
        ),
    )
    assert result["success"] is False
    assert requests == []
    # Default general policy must stay YOLO even beneath a plan parent.
    assert (
        invoker._decide(get_agent("general"), "write", "/workspace/a", "plan")
        == "allow"
    )
    opts.depth, opts.max_depth = 1, 1
    opts.run_subagent = permission
    for name, args in [("task", {}), ("todowrite", {})]:
        result = await invoker.invoke(
            {"tool": name, "callId": name, "arguments": args},
            ToolCallScope(
                agent=get_agent("general"),
                mode="plan",
                opts=opts,
                model="model",
                allowed=allowed,
            ),
        )
        assert result["success"] is False
    invoker.evaluator = PermissionEvaluator(global_rules={"read": "deny"})
    result = await invoker.invoke(
        {"tool": "read", "callId": "global", "arguments": {"path": "/workspace/a"}},
        ToolCallScope(
            agent=get_agent("build"),
            mode="build",
            opts=opts,
            model="model",
            allowed=allowed,
        ),
    )
    assert result["success"] is False


async def test_permission_secret_projection_keeps_exact_action_scope() -> None:
    """Refresh-aware secrets are removed before callbacks but identity stays exact."""
    secrets = ["current-private-token"]
    invoker = ManagedToolInvoker(
        default_tool_registry(),
        FakeAccessor(),
        drop_event,
        secrets=lambda: secrets,
    )
    requests = []

    async def permission(**kwargs):
        requests.append(kwargs)
        return "once"

    opts = RunOptions(on_permission=permission)
    for secret in [secrets[0], "refreshed-private-token"]:
        secrets.append(secret)
        action = f"echo {secret}"
        assert await invoker._resolve_ask(
            PermissionAsk("bash", action, action, "call"), opts
        )
    assert len(requests) == 2
    assert not any(secret in str(requests) for secret in secrets)
    assert requests[0]["action"] == requests[1]["action"]
    assert not permission_scope_matches(
        requests[0]["permission_action"],
        requests[1]["permission_action"],
    )


@pytest.mark.django_db(transaction=True)
def test_repository_checkpoint_rollback_closing_and_missing_generation(
    harness_workspace,
    monkeypatch,
) -> None:
    """Atomic repository writes preserve the last generation on encryption failure."""
    from asgiref.sync import async_to_sync

    from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
    from apps.harness.models.sessions import HarnessMessage
    from apps.harness.repositories.sessions import HarnessSessionRepository

    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        model="openrouter/test/model",
    )
    run = HarnessRun.objects.create(
        session=session,
        assistant_message=HarnessMessage.objects.create(
            session=session, role="assistant"
        ),
        organization_id=session.organization_id,
        harness_id="codex",
        status=HarnessRunStatus.CLOSING,
    )
    store = CodexSessionStore(
        session_id=session.id, run_id=run.id, owner_token=run.owner_token
    )
    external, generation = str(uuid.uuid4()), str(uuid.uuid4())
    async_to_sync(store.save)(external, generation, snapshot(session.id))

    def fail_encrypt(value):
        raise RuntimeError("encryption unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.harness.repositories.engine_transcripts.encrypt_value", fail_encrypt
        )
        with pytest.raises(RuntimeError, match="encryption unavailable"):
            async_to_sync(store.save)(external, str(uuid.uuid4()), snapshot(session.id))
    assert (
        async_to_sync(store.load)(external, home_for(str(session.id)))["generation"]
        == generation
    )
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        HarnessEngineRepository.replace_owned_checkpoint(
            OwnedCheckpoint(
                session_id=session.id,
                run_id=run.id,
                owner_token=run.owner_token,
                external_session_id=external,
                subpath="codex/checkpoint-v1",
                generation="",
                snapshot=snapshot(session.id),
            )
        )
    assert (
        async_to_sync(store.load)(external, home_for(str(session.id)))["generation"]
        == generation
    )


async def test_changed_registry_resumes_with_the_thread_tool_set() -> None:
    """Plugins changed since the thread started never break its next turn.

    The thread keeps the dynamic tools it started with: tools registered
    later are not authorized in it, and the run proceeds to launch (here it
    stops at the missing accessor instead of a fork error).
    """
    from apps.harness.engines.codex.turn import CodexSession
    from tests.apps.harness.engines.codex.codex_fixtures import auth, codex_engine

    engine = codex_engine(
        default_tool_registry(),
        session=CodexSession(
            auth=auth("openrouter"),
            external_session_id=str(uuid.uuid4()),
            engine_state={
                "codex_tools": "old-plugin-schema-fingerprint",
                "codex_dynamic_tools": ["question"],
            },
        ),
    )
    with pytest.raises(NotImplementedError, match="runtime artifacts"):
        await engine.run(
            "Continue",
            "build",
            "openrouter/test/model",
            "build",
            RunOptions(session_id=str(uuid.uuid4())),
        )
    # todowrite and the process tools are registered now but were not
    # part of the thread's dynamic tools.
    assert engine.allowed == {"question"}


async def test_explore_never_exposes_duplicate_managed_bash() -> None:
    """Even a forced allowed name cannot execute duplicate managed shell tools."""
    from apps.harness.access.base import ExecResult

    class ReadAccessor(FakeAccessor):
        @override
        async def exec_wait(
            self,
            command: list[str] | str,
            workdir: str = "/workspace",
            env: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> ExecResult:
            assert command == "ls /workspace"
            return ExecResult(exit_code=0, stdout="source.py\n", stderr="")

    invoker = ManagedToolInvoker(default_tool_registry(), ReadAccessor(), drop_event)
    result = await invoker.invoke(
        {
            "tool": "bash",
            "callId": "safe-shell",
            "arguments": {"command": "ls /workspace"},
        },
        ToolCallScope(
            agent=get_agent("explore"),
            mode="plan",
            opts=RunOptions(),
            model="model",
            allowed={"bash"},
        ),
    )
    assert result["success"] is False
    assert "not authorized" in str(result)


async def test_large_checkpoint_restore_respects_runner_write_cap(tmp_path) -> None:
    """A valid >10 MiB serialized checkpoint restores through bounded file RPCs."""
    import hashlib

    from apps.harness.engines.codex.session_store import restore_snapshot
    from tests.apps.harness.engines.codex.codex_fixtures import LocalAccessor

    accessor = LocalAccessor(tmp_path / "workspace")
    uploaded = []
    write = accessor.write_file

    async def bounded_write(path, content, mode=0o644):
        assert len(content) <= 4 * 1024 * 1024
        uploaded.append(len(content))
        await write(path, content, mode)

    accessor.write_file = bounded_write
    session_id = str(uuid.uuid4())
    home = home_for(session_id)
    payload = b'{"type":"event","text":"' + b"a" * (8 * 1024 * 1024) + b'"}\n'
    name = "sessions/2026/10/20/rollout-large.jsonl"
    record = {
        "version": 1,
        "home": home,
        "files": [
            {
                "path": name,
                "data": base64.b64encode(payload).decode(),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ],
    }
    await restore_snapshot(accessor, home, record)
    assert len(uploaded) == 3
    assert accessor.path(home + "/" + name).read_bytes() == payload
    assert not list(accessor.path(home).parent.glob("restore*"))
