"""A HarnessService wired to a scripted Claude engine and fake account connections."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from typing_extensions import override

from apps.harness.contracts.runs import NewSession
from apps.harness.engines.claude.errors import ClaudeTranscriptError
from apps.harness.engines.connections import (
    AuthConfiguration,
    EngineConnectionService,
)
from apps.harness.engines.runs import HarnessRunService
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import Usage
from apps.harness.services import HarnessService
from tests.apps.harness.engines.claude.bridge_fixtures import permission_decision
from tests.apps.harness.support.fakes import FakeAccessor

#: A credential an engine error quotes; it must never be stored or logged.
LEAKED_TOKEN = "do-not-persist-this-token"


class FakeConnectionService(EngineConnectionService):
    """Return opaque test auth material without consulting real credentials."""

    def __init__(self, connection_id: uuid.UUID) -> None:
        super().__init__()
        self.connection_id = connection_id
        self.resolutions: list[tuple[Any, Any, Any]] = []

    @override
    def resolve(
        self,
        organization_id: uuid.UUID,
        user_id: object,
        connection_id: uuid.UUID | str | None = None,
    ) -> AuthConfiguration:
        self.resolutions.append((organization_id, user_id, connection_id))
        return AuthConfiguration(
            auth_type="api_token",
            token="do-not-persist-this-token",
            connection_id=self.connection_id,
        )


def personal_skill(workspace, name: str, body: str):
    """Create a skill in a personal plugin of the workspace owner."""
    from apps.plugins.models import Plugin, PluginSkill

    plugin = Plugin.objects.create(
        name=f"{name} plugin",
        slug=f"plugin-{uuid.uuid4().hex[:8]}",
        owner_id=workspace.created_by_id,
    )
    return PluginSkill.objects.create(
        plugin=plugin, name=name, slug=f"skill-{uuid.uuid4().hex[:8]}", body=body
    )


class FakeClaudeEngine:
    """Small async engine that exercises runtime callbacks, never Claude SDK."""

    def __init__(
        self, *, behavior: str, kwargs: dict[str, Any], ready: asyncio.Event
    ) -> None:
        self.behavior = behavior
        self.kwargs = kwargs
        self.ready = ready

    async def _run_shell_task(self, agent, model, mode, opts) -> None:
        """Exercise the real SDK message projector and Bash permission hooks."""
        from claude_agent_sdk._internal.message_parser import parse_message

        from apps.harness.agents.definitions import get_agent
        from apps.harness.engines.claude.engine import ClaudeEngine
        from apps.harness.engines.claude.hooks import ClaudeToolHooks
        from apps.harness.engines.claude.permissionbridge import (
            PermissionBridge,
            ToolPolicy,
        )
        from apps.harness.engines.shared.observers import EngineObservers

        engine = ClaudeEngine(
            tools=self.kwargs["tools"],
            accessor=self.kwargs["accessor"],
            observers=EngineObservers(
                emit=self.kwargs["emit"],
                on_child_event=self.kwargs["on_child_event"],
            ),
            evaluator=self.kwargs.get("evaluator"),
        )
        engine._options = opts
        engine._agent = get_agent(agent)
        engine._mode = mode
        engine._model = model
        engine._bridge = bridge = PermissionBridge(
            ToolPolicy(
                tools=engine.tools,
                evaluator=engine.evaluator,
                agent=engine._agent,
                mode=mode,
                max_depth=opts.max_depth,
            ),
            options=opts,
            engine=engine,
        )

        call_id = "local-bash-call"
        arguments = {
            "command": "printf 'local bash output'",
            "workdir": "/workspace",
        }
        decision = await ClaudeToolHooks(bridge, engine).pre_tool_use(
            {"tool_name": "Bash", "tool_input": arguments}, call_id, None
        )
        assert permission_decision(decision) == "allow"

        async def handle(raw_message: dict[str, Any]) -> None:
            message = parse_message(raw_message)
            assert message is not None
            await engine.handle_message(message)

        await handle(
            {
                "type": "system",
                "subtype": "task_started",
                "task_id": "local-bash-task",
                "description": "Run a local shell command",
                "task_type": "local_bash",
                "tool_use_id": call_id,
                "uuid": "local-bash-started",
                "session_id": "claude-sdk-session",
            }
        )
        await handle(
            {
                "type": "system",
                "subtype": "task_progress",
                "task_id": "local-bash-task",
                "description": "Running command",
                "last_tool_name": "Bash",
                "usage": {},
                "tool_use_id": call_id,
                "uuid": "local-bash-progress",
                "session_id": "claude-sdk-session",
            }
        )
        await handle(
            {
                "type": "user",
                "uuid": "local-bash-result",
                "session_id": "claude-sdk-session",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": [{"type": "text", "text": "local bash output"}],
                        }
                    ],
                },
            }
        )
        await handle(
            {
                "type": "system",
                "subtype": "task_notification",
                "task_id": "local-bash-task",
                "tool_use_id": call_id,
                "status": "completed",
                "summary": "local bash output",
                "output_file": "",
                "uuid": "local-bash-notification",
                "session_id": "claude-sdk-session",
            }
        )
        await handle(
            {
                "type": "system",
                "subtype": "task_updated",
                "task_id": "local-bash-task",
                "tool_use_id": call_id,
                "patch": {"status": "completed", "result": "local bash output"},
                "uuid": "local-bash-updated",
                "session_id": "claude-sdk-session",
            }
        )

    async def _preflight(self, opts) -> None:
        """Ask for media reads or edit approval before the run, by behavior."""
        if self.behavior == "media_read":
            allowed = await opts.authorize_file_read("/workspace/images/approved.png")
            assert allowed is True
        if self.behavior in {"ask_permission", "ask_permission_other"}:
            action = (
                "/workspace/src/file.py"
                if self.behavior == "ask_permission"
                else "/workspace/src/other.py"
            )
            response = await opts.on_permission(
                tool="edit",
                action=action,
                title="Edit file",
                call_id="permission-call-1",
                key="permission",
            )
            assert response in {"once", "reject"}

    async def run(self, prompt, agent, model, mode, opts):
        await self._preflight(opts)
        lease = {"lease_id": str(uuid.uuid4()), "epoch": "epoch-test"}
        external_id = self.kwargs.get("external_session_id") or str(uuid.uuid4())
        try:
            await self.kwargs["on_owner"](lease, "reserved")
            await self.kwargs["on_binding"](
                external_id,
                {
                    "harness_id": "claude",
                    "cli_version": "2.1.321",
                    "sdk_version": "0.2.180",
                    "model": model,
                    "mode": mode,
                },
            )
            self.ready.set()
            if self.behavior == "shell_task":
                await self._run_shell_task(agent, model, mode, opts)
            else:
                await self.kwargs["emit"](
                    {
                        "type": "part_updated",
                        "step": 1,
                        "delta": {"text": "Claude: "},
                    }
                )
            if self.behavior in {"cleanup_pending", "closing_error"}:
                await self.kwargs["on_owner"](lease, "closing")
                raise RuntimeError("Claude failed while closing")
            if self.behavior == "subagent":
                await self.kwargs["emit"](
                    {
                        "type": "subtask_started",
                        "subtask_id": "sdk-task-1",
                        "parent_tool_use_id": "tool-call-1",
                        "agent": "explorer",
                        "description": "Inspect the code",
                        "model": model,
                    }
                )
                await self.kwargs["on_child_event"](
                    "tool-call-1",
                    {"type": "part_updated", "step": 1, "delta": {"text": "found it"}},
                )
                await self.kwargs["emit"](
                    {
                        "type": "subtask_finished",
                        "subtask_id": "sdk-task-1",
                        "parent_tool_use_id": "tool-call-1",
                        "agent": "explorer",
                        "status": "completed",
                        "summary": "found it",
                    }
                )
            if self.behavior == "steer":
                # The real engine streams queued messages to the CLI; the fake
                # just takes the next one like the engine's input feed does.
                assert opts.steering is not None
                assert await opts.steering.next() is not None
            if self.behavior == "error":
                raise RuntimeError(f"ANTHROPIC_API_KEY={LEAKED_TOKEN}")
            if self.behavior == "transcript_missing":
                raise ClaudeTranscriptError("is missing")
            if self.behavior == "transcript_oversized":
                raise ClaudeTranscriptError("exceeds the restore limit")
            if self.behavior == "cancel":
                await asyncio.Event().wait()
            await self.kwargs["emit"](
                {"type": "part_updated", "step": 1, "delta": {"text": "done"}}
            )
            from apps.harness.contracts.engine import RunResult

            return RunResult(
                output="Claude: done",
                steps=1,
                usage=Usage(3, 2, 5, 0.01),
                cost=0.01,
                finish_reason=("max_steps" if self.behavior == "max_steps" else "stop"),
                metadata={
                    "harness_id": "claude",
                    "external_session_id": external_id,
                    "cli_version": "2.1.321",
                    "sdk_version": "0.2.180",
                    "model": model,
                    "reasoning_effort": "high",
                },
            )
        finally:
            if self.behavior not in {"cleanup_pending", "closing_error"}:
                await self.kwargs["on_owner"](lease, "released")


class FakeEngineRegistry:
    def __init__(self, behavior: str = "success") -> None:
        self.behavior = behavior
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.ready = asyncio.Event()

    def create(self, harness_id: str, **kwargs: Any) -> FakeClaudeEngine:
        self.created.append((harness_id, kwargs))
        return FakeClaudeEngine(behavior=self.behavior, kwargs=kwargs, ready=self.ready)


def claude_service(
    *,
    connection_id: uuid.UUID,
    behavior: str = "success",
    permissions: PermissionService | None = None,
):
    emitted: list[tuple[str, dict[str, Any]]] = []

    async def emit(name: str, data: dict[str, Any]) -> None:
        emitted.append((name, dict(data)))

    registry = FakeEngineRegistry(behavior)
    connections = FakeConnectionService(connection_id)
    service = HarnessService(
        emit=emit,
        permissions=permissions or PermissionService(),
        accessor_factory=fake_accessor_factory,
        engine_registry=registry,
        engine_connections=connections,
        run_service=HarnessRunService(),
    )
    return service, registry, connections, emitted


async def fake_accessor_factory(workspace_id: str) -> FakeAccessor:
    return FakeAccessor(workspace_id)


async def new_claude_session(
    service,
    harness_workspace,
    *,
    harness_id="claude",
    prompt="Summarize the repository",
):
    from apps.accounts.models import User
    from apps.harness.provider_accounts.service import ProviderAccountService
    from apps.organizations.models import Membership, MembershipRole

    user = User.objects.get(id=harness_workspace.created_by_id)
    Membership.objects.get_or_create(
        organization_id=harness_workspace.runner.organization_id,
        user=user,
        defaults={"role": MembershipRole.MEMBER},
    )
    account = ProviderAccountService().save_account(
        organization_id=harness_workspace.runner.organization_id,
        user=user,
        provider="claude-agent",
        payload={
            "label": "Claude test",
            "auth_type": "api_token",
            "token": "test-claude-token",
        },
    )
    service._engine_connections.connection_id = account.id
    return service.create_session(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt=prompt,
            mode="build",
            harness_id=harness_id,
            connection_id=account.id,
            user_id=harness_workspace.created_by_id,
        ),
    )


def run_task(service: HarnessService, session: HarnessSession) -> asyncio.Task[Any]:
    """Return the live run task of *session*."""
    task = service.run_registry.get_task(str(session.id))
    assert task is not None
    return task


async def finished_run(service: HarnessService, session: HarnessSession) -> None:
    """Wait until the run of *session* finished."""
    await run_task(service, session)
