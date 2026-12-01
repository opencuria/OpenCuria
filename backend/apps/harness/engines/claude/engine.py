"""Claude Code CLI engine hosted through the OpenCuria workspace transport."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    WorkspaceAccessor,
    sanitize_exec_workdir,
)
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.engines.base import RunOptions, RunResult
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
    CLAUDE_ULTRACODE_EFFORT,
    claude_model_effort,
    normalize_claude_effort,
    resolve_claude_sdk_model,
)
from apps.harness.permissions.evaluator import DEFAULT_GLOBAL_RULES, PermissionEvaluator
from apps.harness.prompts.composer import ComposedPrompt
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import LLMMessage, Usage
from apps.harness.redaction import StreamingRedactor, redact_text, redact_value
from apps.harness.tools.base import ToolRegistry, ToolResult

from .events import StepState, WorkflowRun
from .message_projection import FileSnapshot, NativeFileChangeTracker
from .message_projector import ClaudeMessageProjector
from .permissionbridge import PermissionBridge
from .policy import (
    native_tools_for_claude,
)
from .prompt_input import ClaudePromptInput
from .runtime_state import (
    CLI_TOTAL_COST_KEY,
    MANAGED_STATE_PREFIX,
    MAX_MANAGED_PROMPT_BYTES,
    ClaudeRuntimeState,
    validate_claude_skills,
)
from .sdk_server import DynamicSdkServer
from .servers import SERVER_NAME
from .session_files import ClaudeSessionFiles, claude_project_key
from .stream_projection import ClaudeStreamProjection
from .teardown import ClaudeRunTeardown
from .tool_projection import ClaudeToolProjection
from .tool_surface import ClaudeToolSurface
from .transport import ClaudeWorkspaceTransport

log = structlog.get_logger(__name__)
EmitCallback = Callable[[dict[str, Any]], Awaitable[None]]
BindingCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
ChildEventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
OwnerCallback = Callable[[dict[str, str], str], Awaitable[None]]


class ClaudeEngine(
    ClaudeSessionFiles,
    ClaudePromptInput,
    ClaudeToolSurface,
    ClaudeStreamProjection,
    ClaudeToolProjection,
    ClaudeRunTeardown,
):
    """Run one Claude Code session in the selected workspace."""

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor,
        emit: EmitCallback | None = None,
        auth_env: dict[str, str] | None = None,
        external_session_id: str = "",
        session_store: Any | None = None,
        on_binding: BindingCallback | None = None,
        on_child_event: ChildEventCallback | None = None,
        on_owner: OwnerCallback | None = None,
        evaluator: PermissionEvaluator | None = None,
        runtime_artifact_ensurer: Callable[..., Awaitable[Any]] | None = None,
        effort: str = "high",
        engine_state: dict[str, Any] | None = None,
    ) -> None:
        """Bind harness runtime ports and session-scoped SDK state."""
        self.tools = tools
        self.accessor = accessor
        self._emit = emit or self._noop_emit
        self.auth_env = dict(auth_env or {})
        self.external_session_id = (external_session_id or "").strip()
        # The CLI restores its cumulative cost on ``--resume``; remember where
        # the previous turn ended so only this run's cost is reported.
        self._cost_baseline = (
            self._stored_cost_baseline(engine_state)
            if self.external_session_id
            else 0.0
        )
        self.session_store = session_store
        self.on_binding = on_binding
        self.on_child_event = on_child_event
        self.on_owner = on_owner
        self.evaluator = evaluator or PermissionEvaluator(
            global_rules=dict(DEFAULT_GLOBAL_RULES)
        )
        self._artifact_ensurer = runtime_artifact_ensurer
        if self._artifact_ensurer is not None and not callable(self._artifact_ensurer):
            raise TypeError("runtime_artifact_ensurer must be callable")
        self._default_effort = normalize_claude_effort(effort)
        # Set per run: only an ultracode run offers the root Workflow tool.
        self._ultracode = False
        self._options: RunOptions | None = None
        self._image_history: list[LLMMessage] = []
        self._agent: AgentDefinition | None = None
        self._bridge: PermissionBridge | None = None
        self._mode = "build"
        self._client: Any = None
        self._plugin_server: DynamicSdkServer | None = None
        self._sdk_calls_in_flight: dict[str, int] = {}
        self._plugin_tools_pending = False
        self._sdk_server_tools: dict[str, dict[str, str]] = {}
        self._model = ""
        self._cwd = HARNESS_WORKSPACE_ROOT
        self._steps = 0
        self._step_states: dict[str, StepState] = {"": StepState()}
        self._tool_events: dict[str, dict[str, Any]] = {}
        self._wire_to_registry: dict[str, str] = {}
        self._tool_results: dict[str, ToolResult] = {}
        self._tool_arguments: dict[str, dict[str, Any]] = {}
        self._native_file_snapshots: dict[str, FileSnapshot] = {}
        self._managed_root = ""
        self._runtime_state = ClaudeRuntimeState(
            accessor=accessor,
            auth_env=self.auth_env,
            root=MANAGED_STATE_PREFIX.rstrip("/"),
            sdk_version=CLAUDE_AGENT_SDK_VERSION,
        )
        self._subtask_by_tool: dict[str, str] = {}
        self._agent_parent_tool: dict[str, str] = {}
        self._agent_depth: dict[str, int] = {}
        self._agent_kind: dict[str, str] = {}
        self._agent_type_raw: dict[str, str] = {}
        self._started_subtasks: set[str] = set()
        self._finished_subtasks: set[str] = set()
        self._subtask_terminal_status: dict[str, str] = {}
        self._subtask_terminal_summary: dict[str, str] = {}
        self._stopped_subagents: set[str] = set()
        self._pending_task_tool_ids: set[str] = set()
        self._workflow_runs: dict[str, WorkflowRun] = {}
        self._root_text: list[str] = []
        self._root_reasoning: list[str] = []
        self._stream_redactors: dict[tuple[str, str, int, str], StreamingRedactor] = {}
        self._pending_stream_text: dict[tuple[str, str, int, str], str] = {}
        self._early_queued_calls: set[str] = set()
        self._projected_tool_calls: dict[str, asyncio.Event] = {}
        self._child_text: dict[str, str] = {}
        self._bound_session_ids: set[str] = set()
        self._managed_skill_names: set[str] = set()
        self._owner_released = False
        self._native_file_change_tracker = NativeFileChangeTracker(accessor)
        self._message_projector = ClaudeMessageProjector(
            self,
            cli_version=CLAUDE_CODE_CLI_VERSION,
            sdk_version=CLAUDE_AGENT_SDK_VERSION,
        )

    @staticmethod
    async def _noop_emit(_event: dict[str, Any]) -> None:
        """Discard events when no harness observer is configured."""

    def _event_secrets(self) -> tuple[str, ...]:
        """Return run-local credential values without exposing them to events."""
        return tuple(self.auth_env.values())

    def _sanitize_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """Sanitize the complete event again at each root/child sink boundary."""
        result = redact_value(event, self._event_secrets())
        return result if isinstance(result, dict) else {}

    async def _send(self, event: dict[str, Any]) -> None:
        """Forward a root event without letting observer failures abort a run."""
        if event.get("type") == "subtask_finished" and event.get("parent_tool_use_id"):
            from apps.harness.mcp_client.scopes import close_desktop_agent_scope

            await close_desktop_agent_scope(
                self.tools, f"claude:{event['parent_tool_use_id']}"
            )
        try:
            await self._emit(self._sanitize_event(event))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - observer isolation
            log.warning(
                "claude_engine_emit_failed",
                event_type=event.get("type"),
                error=type(exc).__name__,
            )

    async def _publish(
        self, event: dict[str, Any], *, parent_tool_use_id: str | None = None
    ) -> None:
        """Route nested events to the parent task without losing ownership."""
        if not parent_tool_use_id:
            await self._send(event)
            return
        if self.on_child_event is None:
            return
        try:
            await self.on_child_event(parent_tool_use_id, self._sanitize_event(event))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - observer isolation
            log.warning("claude_child_event_failed", error=type(exc).__name__)

    async def _notify_owner(self, lease: Any, phase: str) -> None:
        """Publish fenced runner lease ownership to the run owner."""
        if self.on_owner is None:
            return
        await self.on_owner(
            {**lease.owner, "owner_id": lease.owner_id},
            phase,
        )

    async def run(
        self,
        prompt: str,
        agent_name: str,
        model: str,
        mode: str = "build",
        opts: RunOptions | None = None,
    ) -> RunResult:
        """Run one complete Claude session through the scoped workspace CLI."""
        if mode not in {"plan", "build"}:
            raise ValueError(f"Invalid mode '{mode}'; expected plan|build")
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        options = opts or RunOptions()
        skills = validate_claude_skills(options.skills)
        options.once_approved = set()
        agent = get_agent(agent_name)
        if agent.mode == "hidden":
            raise ValueError("Claude engine cannot run hidden helper agents")
        depth = max(0, int(options.depth or 0))
        max_depth = options.max_depth if options.max_depth > 0 else DEFAULT_MAX_DEPTH
        if depth > max_depth:
            raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")
        self._options = options
        self._agent = agent
        self._mode = mode
        self._model = resolve_claude_sdk_model(model)
        self._cwd = sanitize_exec_workdir(options.cwd or HARNESS_WORKSPACE_ROOT)
        self._project_key = claude_project_key(self._cwd, guest_of(self.accessor))
        if not re.fullmatch(r"[A-Za-z0-9-]{1,255}", self._project_key):
            raise ValueError("Claude SDK produced an unsafe project key")
        bind_project_key = getattr(self.session_store, "bind_project_key", None)
        if callable(bind_project_key):
            bind_project_key(self._project_key)
        self._reset_run_state()
        self._bridge = PermissionBridge(
            tools=self.tools,
            evaluator=self.evaluator,
            options=options,
            agent=agent,
            mode=mode,
            max_depth=max_depth,
            engine=self,
        )
        transcript = (
            self._runtime_state.valid_external_session_id(self.external_session_id)
            if self.external_session_id
            else ""
        )
        directory = self._bounded_session_dir(options.session_id)
        root = f"{MANAGED_STATE_PREFIX}{directory}"
        self._managed_root = root
        self._native_file_snapshots.clear()
        config = f"{root}/config"
        prompt_file = f"{root}/system-prompt.md"
        if self.external_session_id:
            resume_key = hashlib.sha256(self.external_session_id.encode()).hexdigest()[
                :16
            ]
            config += f"/resume-{resume_key}"
        await self._runtime_state.ensure_managed_dir(config)
        await self._runtime_state.ensure_managed_dir(root)
        self._sdk_version()
        binary = await self._ensure_cli()
        await self._restore_transcript(
            external_id=self.external_session_id, cwd=self._cwd, config_dir=config
        )
        schemas = self._schemas(agent, mode, depth, max_depth)
        sdk_schemas = self._bridge_schemas_for_sdk(schemas)
        skill_names = await self._runtime_state.write_skills_plugin(root, skills)
        self._managed_skill_names = set(skill_names)
        if agent.name == "explore":
            self._managed_skill_names.clear()
        composed = ComposedPrompt(
            system=opencuria_context(agent, guest_of(self.accessor))
        )
        system = composed.system
        if len(system.encode()) > MAX_MANAGED_PROMPT_BYTES:
            raise ValueError(
                "Composed Claude system prompt exceeds the managed size limit"
            )
        await self._runtime_state.write_managed_file(prompt_file, system.encode())
        effort = normalize_claude_effort(
            getattr(options, "reasoning_effort", "")
            or getattr(options, "claude_effort", "")
            or self._default_effort
        )
        self._ultracode = effort == CLAUDE_ULTRACODE_EFFORT
        settings = self._runtime_state.settings(mode)
        settings_path = f"{root}/settings.json"
        await self._runtime_state.write_managed_file(
            settings_path, json.dumps(settings, separators=(",", ":")).encode()
        )
        # The SDK's mirror batcher requires paths under /workspace even though
        # the SDK itself launches the CLI with no forwarded options on custom
        # transports. Set the mirrored CLI config root explicitly there.
        if not transcript:
            transcript = str(uuid.uuid4())
        argv = self._runtime_state.build_command(
            binary=binary,
            prompt_path=prompt_file,
            model=self._model,
            effort=effort,
            permission_mode="plan" if mode == "plan" else "default",
            native_tools=native_tools_for_claude(
                tools=self.tools,
                agent=agent,
                evaluator=self.evaluator,
                mode=mode,
                depth=depth,
                max_depth=max_depth,
                selected_skills=list(self._managed_skill_names),
                ultracode=self._ultracode,
            ),
            external_session_id=self.external_session_id,
            fresh_session_id=transcript,
            has_session_store=self.session_store is not None,
            plugin_dir=(
                f"{root}/opencuria-skills" if self._managed_skill_names else None
            ),
            settings_path=settings_path,
        )
        try:
            from claude_agent_sdk import (
                ClaudeAgentOptions,
                ClaudeSDKClient,
                ResultError,
            )
        except ImportError as exc:
            raise RuntimeError("claude-agent-sdk is not installed") from exc
        self._sdk_calls_in_flight = {}
        self._plugin_tools_pending = False
        self._plugin_server = None
        self._client = None
        self._sdk_server = DynamicSdkServer(SERVER_NAME)
        self._sdk_server.set_tools(self._sdk_tools(sdk_schemas))
        self._sdk_server_tools = {
            SERVER_NAME: {
                registry: wire for wire, registry in self._wire_to_registry.items()
            }
        }
        native_cli_tools = native_tools_for_claude(
            tools=self.tools,
            agent=agent,
            evaluator=self.evaluator,
            mode=mode,
            depth=depth,
            max_depth=max_depth,
            selected_skills=list(self._managed_skill_names),
            ultracode=self._ultracode,
        )
        self._runtime_state.auth_env = self.auth_env
        mirror_env = self._runtime_state.cli_environment(config)
        max_turns = options.max_steps or agent.steps
        if max_turns is not None:
            argv.extend(["--max-turns", str(max_turns)])
        sdk_options = ClaudeAgentOptions(
            cwd=self._cwd,
            env=mirror_env,
            can_use_tool=self._can_use_tool,
            hooks=self._permission_hooks(),
            mcp_servers={SERVER_NAME: self._sdk_server.config},
            session_store=self.session_store,
            session_store_flush="eager",
            resume=self.external_session_id or None,
            session_id=transcript if not self.external_session_id else None,
            include_partial_messages=True,
            include_hook_events=True,
            forward_subagent_text=True,
            verbatim_prompts=True,
            setting_sources=[],
            strict_mcp_config=True,
            settings=settings_path,
            model=self._model,
            # The CLI argv carries ``--effort ultracode``; the SDK option is
            # typed to model efforts, so give it the level the CLI runs at.
            effort=claude_model_effort(effort),
            max_turns=max_turns,
            permission_mode="plan" if mode == "plan" else "default",
            system_prompt=self._runtime_state.sdk_system_prompt(),
            tools=native_cli_tools,
            agents=await self._agent_definitions(),
            skills=(
                sorted(self._managed_skill_names) if self._managed_skill_names else None
            ),
        )
        lease = None
        client = None
        transport = None
        run_error: BaseException | None = None
        try:
            from apps.harness.computer_use.desktop_leases import DesktopLease

            owner_task = asyncio.current_task()
            lease = DesktopLease(
                self.accessor,
                kind="agent",
                owner_id=directory,
                on_failure=owner_task.cancel if owner_task else None,
            )
            await lease.reserve()
            await self._notify_owner(lease, "reserved")
            transport = ClaudeWorkspaceTransport(
                self.accessor,
                argv,
                cwd=self._cwd,
                env=self._runtime_state.cli_environment(config),
                owner=lease.owner,
            )
            client = ClaudeSDKClient(options=sdk_options, transport=transport)

            steering = options.steering

            # Let the SDK own the input-stream lifecycle: its async-iterable
            # connect path keeps stdin available through task continuations,
            # then closes it once the session reaches idle.
            self._client = client
            await client.connect(self._input_stream(prompt, steering))
            terminal = None
            output = ""
            usage = Usage()
            try:
                async for message in client.receive_messages():
                    outcome = await self._message_projector.handle_message(message)
                    if outcome is not None:
                        terminal, output, usage = outcome
                        if steering is not None:
                            # The turn is over: later steers become a follow-up
                            # run and the SDK may close the CLI's stdin.
                            steering.end_feed()
                        await self._message_projector.bind_external_session(
                            str(terminal.session_id or "")
                        )
            except ResultError as exc:
                # The CLI deliberately exits nonzero after error_max_turns;
                # the SDK raises again after delivering its result message.
                if not (
                    terminal is not None
                    and terminal.subtype == "error_max_turns"
                    and isinstance(exc.data, dict)
                    and exc.data.get("subtype") == "error_max_turns"
                ):
                    raise
            if terminal is None:
                raise RuntimeError("Claude Code stream ended without a result message")
            await self._flush_stream_redactors()
            if not output:
                output = "".join(self._root_text)
            output = redact_text(output, self._event_secrets())
            cli_total_cost = usage.cost
            usage = self._per_run_usage(usage)
            await self._flush_open_steps(usage)
            finish = (
                "aborted"
                if getattr(terminal, "terminal_reason", "")
                in {"aborted_streaming", "aborted_tools"}
                else "max_steps"
                if terminal.subtype == "error_max_turns"
                else "stop"
            )
            return RunResult(
                output=output,
                steps=max(self._steps, int(terminal.num_turns or 0), 1),
                usage=usage,
                cost=usage.cost,
                finish_reason=finish,
                metadata={
                    "harness_id": "claude",
                    "external_session_id": str(terminal.session_id or transcript),
                    "cli_version": CLAUDE_CODE_CLI_VERSION,
                    "sdk_version": CLAUDE_AGENT_SDK_VERSION,
                    "model": self._model,
                    "reasoning_effort": effort,
                    "context_sources": list(composed.sources),
                    "context_truncated": bool(composed.truncated),
                    CLI_TOTAL_COST_KEY: cli_total_cost,
                },
            )
        except asyncio.CancelledError as exc:
            for pending_call_id in list(self._native_file_snapshots):
                self._clear_native_snapshot(pending_call_id)
            run_error = exc

            await self._shield_cancelled_cleanup(client)
            raise
        except Exception as exc:
            for pending_call_id in list(self._native_file_snapshots):
                self._clear_native_snapshot(pending_call_id)
            run_error = exc
            await self._finalize_abandoned_tools(
                "Claude run ended before the tool completed"
            )
            for scope, state in list(self._step_states.items()):
                if state.started:
                    await self._finish_step(scope)
            raise
        finally:
            close_error, owner_released = await self._close_run_process(
                client, transport, lease, run_error
            )
            if close_error is not None and run_error is None:
                raise RuntimeError(
                    "Claude process cleanup could not be confirmed"
                ) from None
            if close_error is not None:
                log.error(
                    "claude_process_cleanup_unconfirmed",
                    error=type(close_error).__name__,
                )
            if lease is not None and owner_released and close_error is None:
                self._owner_released = True
            self._clear_run_state()

    def _reset_run_state(self) -> None:
        """Start a run with empty projection, tool and subtask state."""
        self._steps = 0
        # Root partial messages are enabled for every run (see SDK options).
        self._step_states = {"": StepState(streams_partials=True)}
        self._tool_events.clear()
        self._stream_redactors.clear()
        self._pending_stream_text.clear()
        self._early_queued_calls.clear()
        self._projected_tool_calls.clear()
        self._wire_to_registry.clear()
        self._tool_results.clear()
        self._tool_arguments.clear()
        self._subtask_by_tool.clear()
        self._agent_parent_tool.clear()
        self._agent_depth.clear()
        self._agent_kind.clear()
        self._agent_type_raw.clear()
        self._started_subtasks.clear()
        self._finished_subtasks.clear()
        self._subtask_terminal_status.clear()
        self._subtask_terminal_summary.clear()
        self._stopped_subagents.clear()
        self._pending_task_tool_ids.clear()
        self._workflow_runs.clear()
        self._root_text.clear()
        self._root_reasoning.clear()
        self._child_text.clear()
        self._bound_session_ids.clear()
        self._owner_released = False

    def _clear_run_state(self) -> None:
        """Drop run-scoped references once the CLI process has been released."""
        self._native_file_snapshots.clear()
        self._options = None
        self._agent = None
        self._bridge = None
        self._client = None
        self._plugin_server = None
        self._wire_to_registry.clear()
        self._tool_events.clear()
        self._tool_results.clear()
        self._tool_arguments.clear()
        self._managed_skill_names.clear()
