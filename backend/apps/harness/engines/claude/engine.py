"""Claude Code CLI engine hosted through the OpenCuria workspace transport."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import structlog
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultError,
    ResultMessage,
)
from claude_agent_sdk.types import SessionStore
from typing_extensions import override

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    WorkspaceAccessor,
    sanitize_exec_workdir,
)
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts.engine import (
    DURABLE_EVENTS,
    EventNotStoredError,
    RunOptions,
    RunResult,
)
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
    CLAUDE_ULTRACODE_EFFORT,
    claude_model_effort,
    normalize_claude_effort,
    resolve_claude_sdk_model,
)
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.engines.shared.tasks import cancel_current_task
from apps.harness.mcp_client.scopes import close_desktop_agent_scope
from apps.harness.permissions.evaluator import DEFAULT_GLOBAL_RULES, PermissionEvaluator
from apps.harness.prompts.composer import ComposedPrompt
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import Usage
from apps.harness.redaction import redact_text, redact_value
from apps.harness.tools.base import ToolRegistry
from apps.plugins.services.skill_documents import SkillPackage

from .background_tasks import BackgroundTaskGate, background_task_wait_seconds
from .deferred_calls import DeferredCalls
from .engine_base import ArtifactEnsurer
from .events import StepState
from .handover import ClaudeHandover
from .message_projection import NativeFileChangeTracker
from .message_projector import ClaudeMessageProjection
from .permissionbridge import PermissionBridge, ToolPolicy
from .policy import ToolScope, native_tools_for_claude
from .prompt_input import ClaudePromptInput
from .runtime_state import (
    CLI_TOTAL_COST_KEY,
    MANAGED_STATE_PREFIX,
    MAX_MANAGED_PROMPT_BYTES,
    ClaudeRuntimeState,
    CliLaunch,
    validate_claude_skills,
)
from .safe_point import SafePoint
from .sdk_server import DynamicSdkServer
from .servers import SERVER_NAME
from .session_files import ClaudeSessionFiles, claude_project_key
from .stream_projection import ClaudeStreamProjection
from .teardown import ClaudeRunTeardown
from .tool_projection import ClaudeToolProjection
from .tool_surface import ClaudeToolSurface
from .transport import ClaudeWorkspaceTransport

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ClaudeSession:
    """The harness session a Claude engine runs: credentials, transcript, effort."""

    #: Provider credentials for the CLI's environment (never put into events).
    auth_env: Mapping[str, str] = field(default_factory=dict)
    #: Claude transcript to resume ("" starts a new one).
    external_session_id: str = ""
    session_store: SessionStore | None = None
    #: Engine state stored with the session (e.g. the CLI's cumulative cost).
    engine_state: Mapping[str, object] | None = None
    effort: str = "high"
    #: Provisions the CLI; by default the accessor's runtime artifacts do.
    artifact_ensurer: ArtifactEnsurer | None = None


@dataclass(frozen=True)
class _RunScope:
    """The validated inputs of one run."""

    prompt: str
    options: RunOptions
    agent: AgentDefinition
    mode: str
    depth: int
    max_depth: int
    skills: list[SkillPackage]


@dataclass(frozen=True)
class _RunFiles:
    """Managed state of one run inside the workspace."""

    #: Lease owner and state directory name of the run.
    directory: str
    root: str
    #: CLI config directory (per resumed transcript).
    config: str
    settings_path: str


@dataclass(frozen=True)
class _Launch:
    """Everything the CLI process of one run starts with."""

    files: _RunFiles
    argv: list[str]
    sdk_options: ClaudeAgentOptions
    #: Transcript id the CLI resumes or starts.
    transcript: str
    effort: str
    composed: ComposedPrompt


@dataclass
class _RunProcess:
    """The resources a run acquired so far; released on every exit."""

    lease: DesktopLease | None = None
    transport: ClaudeWorkspaceTransport | None = None
    client: ClaudeSDKClient | None = None


def _finish_reason(terminal: ResultMessage) -> str:
    """Return why the turn ended by the CLI's last result."""
    if terminal.deferred_tool_use is not None:
        return HANDOVER_FINISH
    if getattr(terminal, "terminal_reason", "") in {
        "aborted_streaming",
        "aborted_tools",
    }:
        return "aborted"
    return "max_steps" if terminal.subtype == "error_max_turns" else "stop"


def _expected_max_turns_error(terminal: ResultMessage | None, exc: ResultError) -> bool:
    """Return whether the SDK re-raises the CLI's deliberate max-turns exit."""
    return (
        terminal is not None
        and terminal.subtype == "error_max_turns"
        and exc.data.get("subtype") == "error_max_turns"
    )


class ClaudeEngine(
    ClaudeMessageProjection,
    ClaudeSessionFiles,
    ClaudePromptInput,
    ClaudeToolSurface,
    ClaudeStreamProjection,
    ClaudeToolProjection,
    ClaudeHandover,
    ClaudeRunTeardown,
):
    """Run one Claude Code session in the selected workspace."""

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor,
        session: ClaudeSession | None = None,
        observers: EngineObservers | None = None,
        evaluator: PermissionEvaluator | None = None,
    ) -> None:
        """Bind harness runtime ports and session-scoped SDK state."""
        session = session or ClaudeSession()
        observers = observers or EngineObservers()
        self.tools = tools
        self.accessor = accessor
        self._emit = observers.emit or self._noop_emit
        self.on_binding = observers.on_binding
        self.on_child_event = observers.on_child_event
        self.on_owner = observers.on_owner
        self.auth_env = dict(session.auth_env)
        self.external_session_id = (session.external_session_id or "").strip()
        # The CLI restores its cumulative cost on ``--resume``; remember where
        # the previous turn ended so only this run's cost is reported.
        self._cost_baseline = (
            self._stored_cost_baseline(session.engine_state)
            if self.external_session_id
            else 0.0
        )
        self.session_store = session.session_store
        self.evaluator = evaluator or PermissionEvaluator(
            global_rules=dict(DEFAULT_GLOBAL_RULES)
        )
        self._artifact_ensurer = session.artifact_ensurer
        self._default_effort = normalize_claude_effort(session.effort)
        self._runtime_state = ClaudeRuntimeState(
            accessor=accessor,
            auth_env=self.auth_env,
            root=MANAGED_STATE_PREFIX.rstrip("/"),
            sdk_version=CLAUDE_AGENT_SDK_VERSION,
        )
        self._native_file_change_tracker = NativeFileChangeTracker(accessor)
        self._init_run_state()

    def _init_run_state(self) -> None:
        """Create the run configuration and projection state of a fresh engine."""
        # Set per run: only an ultracode run offers the root Workflow tool.
        self.ultracode = False
        self._options = None
        self._image_history = []
        self._agent = None
        self._bridge = None
        self._mode = "build"
        self._client = None
        self._plugin_server = None
        self._sdk_calls_in_flight = {}
        self._plugin_tools_pending = False
        self._sdk_server_tools = {}
        self._model = ""
        self.cwd = HARNESS_WORKSPACE_ROOT
        self._native_file_snapshots = {}
        self._managed_root = ""
        self.managed_skill_names = set()
        self._task_gate = self._new_task_gate()
        self._reset_run_state()

    def _new_task_gate(self) -> BackgroundTaskGate:
        """Return the background-task gate of a run."""
        return BackgroundTaskGate(
            wait_seconds=background_task_wait_seconds(),
            stop_task=self._stop_background_task,
            on_release=self._end_steering_feed,
        )

    async def _stop_background_task(self, task_id: str) -> None:
        """Stop one CLI task over the run's still open control channel."""
        client = self._client
        if client is None:
            raise RuntimeError("Claude client is not connected")
        await client.stop_task(task_id)

    def _end_steering_feed(self) -> None:
        """Turn later steers into a follow-up run: the CLI's input ends."""
        steering = self._options.steering if self._options is not None else None
        if steering is not None:
            steering.end_feed()

    @staticmethod
    async def _noop_emit(_event: dict[str, Any]) -> None:
        """Discard events when no harness observer is configured."""

    @override
    def event_secrets(self) -> tuple[str, ...]:
        """Return run-local credential values without exposing them to events."""
        return tuple(self.auth_env.values())

    def _outward(self, event: dict[str, Any]) -> dict[str, Any]:
        """Return *event* as others may see it: redacted, under the chat's ids."""
        result = redact_value(event, self.event_secrets())
        if not isinstance(result, dict):
            return {}
        for key in ("call_id", "parent_tool_use_id"):
            if isinstance(result.get(key), str):
                result[key] = self.public_id(result[key])
        return result

    @override
    async def _send(self, event: dict[str, Any]) -> None:
        """Forward a root event; the turn ends if it recorded what happened.

        Raises:
            EventNotStoredError: The first time such an event was lost.
        """
        if event.get("type") == "subtask_finished" and event.get("parent_tool_use_id"):
            await close_desktop_agent_scope(
                self.tools, f"claude:{event['parent_tool_use_id']}"
            )
        await self._deliver(event, self._emit(self._outward(event)))

    async def _deliver(self, event: dict[str, Any], sending: Awaitable[None]) -> None:
        """Wait until *event* was taken; go on without one the turn can spare.

        Raises:
            EventNotStoredError: The first time, when it records what the turn did.
        """
        kind = str(event.get("type"))
        try:
            await sending
        except Exception as exc:
            log.warning(
                "claude_engine_emit_failed",
                event_type=kind,
                exc_info=True,
                secret_safe=True,
            )
            if kind in DURABLE_EVENTS and self._failure is None and not self._ending:
                self._failure = EventNotStoredError(kind)
                raise self._failure from exc

    @override
    async def publish(
        self, event: dict[str, Any], *, parent_tool_use_id: str | None = None
    ) -> None:
        """Route nested events to the parent task without losing ownership."""
        if not parent_tool_use_id:
            await self._send(event)
            return
        if self.on_child_event is None:
            return
        parent = self.public_id(parent_tool_use_id)
        await self._deliver(event, self.on_child_event(parent, self._outward(event)))

    @override
    async def _notify_owner(self, lease: DesktopLease, phase: str) -> None:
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
        scope = self._scope(prompt, agent_name, mode, opts)
        self._start_run(scope, model)
        launch = await self._prepare_launch(scope)
        return await self._execute(scope, launch)

    @staticmethod
    def _scope(
        prompt: str, agent_name: str, mode: str, opts: RunOptions | None
    ) -> _RunScope:
        """Validate the run's inputs."""
        if mode not in {"plan", "build"}:
            raise ValueError(f"Invalid mode '{mode}'; expected plan|build")
        options = opts or RunOptions()
        if options.resume is None and not (prompt or "").strip():
            raise ValueError("prompt must not be empty")
        skills = validate_claude_skills(options.skills)
        options.once_approved = set()
        agent = get_agent(agent_name)
        if agent.mode == "hidden":
            raise ValueError("Claude engine cannot run hidden helper agents")
        depth = max(0, int(options.depth or 0))
        max_depth = options.max_depth if options.max_depth > 0 else DEFAULT_MAX_DEPTH
        if depth > max_depth:
            raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")
        return _RunScope(prompt, options, agent, mode, depth, max_depth, skills)

    def _start_run(self, scope: _RunScope, model: str) -> None:
        """Set the run configuration, reset projection state, open the bridge."""
        options = scope.options
        self._options = options
        self._agent = scope.agent
        self._mode = scope.mode
        self._model = resolve_claude_sdk_model(model)
        self.cwd = sanitize_exec_workdir(options.cwd or HARNESS_WORKSPACE_ROOT)
        self._project_key = claude_project_key(self.cwd, guest_of(self.accessor))
        if not re.fullmatch(r"[A-Za-z0-9-]{1,255}", self._project_key):
            raise ValueError("Claude SDK produced an unsafe project key")
        bind_project_key = getattr(self.session_store, "bind_project_key", None)
        if callable(bind_project_key):
            bind_project_key(self._project_key)
        self._reset_run_state()
        self._continue_turn()
        self._bridge = PermissionBridge(
            ToolPolicy(
                tools=self.tools,
                evaluator=self.evaluator,
                agent=scope.agent,
                mode=scope.mode,
                max_depth=scope.max_depth,
            ),
            options=options,
            engine=self,
        )

    async def _prepare_launch(self, scope: _RunScope) -> _Launch:
        """Write the run's managed files and build the CLI and SDK options."""
        resumed = (
            self._runtime_state.valid_external_session_id(self.external_session_id)
            if self.external_session_id
            else ""
        )
        files = await self._prepare_state_dirs(scope)
        self._sdk_version()
        binary = await self._ensure_cli()
        await self._restore_transcript(
            external_id=self.external_session_id, config_dir=files.config
        )
        sdk_schemas = self._bridge_schemas_for_sdk(
            self._schemas(scope.agent, scope.mode, scope.depth, scope.max_depth)
        )
        composed = await self._write_prompt_files(scope, files.root)
        effort = normalize_claude_effort(
            getattr(scope.options, "reasoning_effort", "")
            or getattr(scope.options, "claude_effort", "")
            or self._default_effort
        )
        self.ultracode = effort == CLAUDE_ULTRACODE_EFFORT
        await self._runtime_state.write_managed_file(
            files.settings_path,
            json.dumps(
                self._runtime_state.settings(scope.mode), separators=(",", ":")
            ).encode(),
        )
        # The SDK's mirror batcher requires paths under /workspace even though
        # the SDK itself launches the CLI with no forwarded options on custom
        # transports. Set the mirrored CLI config root explicitly there.
        transcript = resumed or str(uuid.uuid4())
        native_tools = self._native_tools(scope)
        self._serve_tools(sdk_schemas)
        argv = self._runtime_state.build_command(
            CliLaunch(
                binary=binary,
                prompt_path=f"{files.root}/system-prompt.md",
                model=self._model,
                effort=effort,
                permission_mode="plan" if scope.mode == "plan" else "default",
                native_tools=native_tools,
                external_session_id=self.external_session_id,
                fresh_session_id=transcript,
                has_session_store=self.session_store is not None,
                plugin_dir=(
                    f"{files.root}/opencuria-skills"
                    if self.managed_skill_names
                    else None
                ),
                settings_path=files.settings_path,
                mcp_servers=tuple(self._sdk_server_tools),
            )
        )
        sdk_options = await self._sdk_options(
            scope, files, transcript, effort, native_tools
        )
        if sdk_options.max_turns is not None:
            argv.extend(["--max-turns", str(sdk_options.max_turns)])
        return _Launch(files, argv, sdk_options, transcript, effort, composed)

    async def _prepare_state_dirs(self, scope: _RunScope) -> _RunFiles:
        """Create the run's managed state and CLI config directories."""
        directory = self._bounded_session_dir(scope.options.session_id)
        root = f"{MANAGED_STATE_PREFIX}{directory}"
        self._managed_root = root
        self._native_file_snapshots.clear()
        config = f"{root}/config"
        if self.external_session_id:
            digest = hashlib.sha256(self.external_session_id.encode()).hexdigest()
            config += f"/resume-{digest[:16]}"
        await self._runtime_state.ensure_managed_dir(config)
        await self._runtime_state.ensure_managed_dir(root)
        return _RunFiles(directory, root, config, f"{root}/settings.json")

    async def _write_prompt_files(self, scope: _RunScope, root: str) -> ComposedPrompt:
        """Write the plugin skills and the composed system prompt.

        A turn that goes on keeps the skill folders it began with.
        """
        if self._resumed is None:
            names = await self._runtime_state.write_skills_plugin(root, scope.skills)
            self.managed_skill_names = (
                set() if scope.agent.name == "explore" else set(names)
            )
        composed = ComposedPrompt(
            system=opencuria_context(scope.agent, guest_of(self.accessor))
        )
        system = composed.system.encode()
        if len(system) > MAX_MANAGED_PROMPT_BYTES:
            raise ValueError(
                "Composed Claude system prompt exceeds the managed size limit"
            )
        await self._runtime_state.write_managed_file(f"{root}/system-prompt.md", system)
        return composed

    def _native_tools(self, scope: _RunScope) -> list[str]:
        """Return the native CLI tools the run's agent may use."""
        names = native_tools_for_claude(
            ToolScope(
                tools=self.tools,
                agent=scope.agent,
                evaluator=self.evaluator,
                mode=scope.mode,
                depth=scope.depth,
                max_depth=scope.max_depth,
                selected_skills=list(self.managed_skill_names),
                ultracode=self.ultracode,
            )
        )
        return self._with_pending_tool(names)

    def _serve_tools(self, sdk_schemas: list[dict[str, Any]]) -> None:
        """Start the run's in-process MCP server with the registry tools."""
        self._sdk_calls_in_flight = {}
        self._plugin_tools_pending = False
        self._plugin_server = None
        self._client = None
        self._sdk_server = DynamicSdkServer(SERVER_NAME)
        self._sdk_server.set_tools(self._sdk_tools(sdk_schemas))
        self._sdk_server_tools = {
            SERVER_NAME: {
                registry: wire for wire, registry in self.wire_to_registry.items()
            }
        }
        self._serve_pending_tool(sdk_schemas)

    async def _sdk_options(
        self,
        scope: _RunScope,
        files: _RunFiles,
        transcript: str,
        effort: str,
        native_tools: list[str],
    ) -> ClaudeAgentOptions:
        """Return the SDK options of the run's client."""
        self._runtime_state.auth_env = self.auth_env
        permission_mode = "plan" if scope.mode == "plan" else "default"
        limit = scope.options.max_steps or scope.agent.steps
        return ClaudeAgentOptions(
            cwd=self.cwd,
            env=self._runtime_state.cli_environment(files.config),
            can_use_tool=self._can_use_tool,
            hooks=self._permission_hooks(),
            mcp_servers={
                server.name: server.config
                for server in (self._sdk_server, self._plugin_server)
                if server is not None
            },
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
            settings=files.settings_path,
            model=self._model,
            # The CLI argv carries ``--effort ultracode``; the SDK option is
            # typed to model efforts, so give it the level the CLI runs at.
            effort=claude_model_effort(effort),
            max_turns=max(1, limit - self._turns) if limit else None,
            permission_mode=permission_mode,
            system_prompt=self._runtime_state.sdk_system_prompt(),
            tools=native_tools,
            agents=await self._agent_definitions(),
            skills=(
                sorted(self.managed_skill_names) if self.managed_skill_names else None
            ),
        )

    async def _execute(self, scope: _RunScope, launch: _Launch) -> RunResult:
        """Run the CLI to its result; release the process on every exit."""
        process = _RunProcess()
        run_error: BaseException | None = None
        try:
            client = await self._start_process(process, scope, launch)
            terminal, output, usage = await self._converse(client)
            self.safe_point.close()
            return await self._finish_run(terminal, output, usage, launch)
        except asyncio.CancelledError as exc:
            self._begin_ending()
            run_error = exc
            await self._shield_cancelled_cleanup(process.client)
            raise
        except Exception as exc:
            self._begin_ending()
            run_error = exc
            await self._finalize_abandoned_tools(
                "Claude run ended before the tool completed"
            )
            for step_scope, state in list(self.step_states.items()):
                if state.started:
                    await self._finish_step(step_scope)
            raise
        finally:
            await self._release_process(process, run_error)

    async def _start_process(
        self, process: _RunProcess, scope: _RunScope, launch: _Launch
    ) -> ClaudeSDKClient:
        """Reserve the agent lease, start the CLI and connect the SDK client."""
        lease = process.lease = DesktopLease(
            self.accessor,
            kind="agent",
            owner_id=launch.files.directory,
            on_failure=cancel_current_task(),
        )
        await lease.reserve()
        await self._notify_owner(lease, "reserved")
        transport = process.transport = ClaudeWorkspaceTransport(
            self.accessor,
            launch.argv,
            cwd=self.cwd,
            env=self._runtime_state.cli_environment(launch.files.config),
            owner=lease.owner,
        )
        transport.on_message = self._observe_frame
        client = process.client = ClaudeSDKClient(
            options=launch.sdk_options, transport=transport
        )
        # The input stream ends once the task gate releases it; the SDK then
        # closes stdin when the CLI reports idle (see BackgroundTaskGate).
        self._client = client
        await client.connect(self._input_stream(scope.prompt, scope.options.steering))
        await self._expect_deferred_call(client)
        return client

    async def _converse(
        self, client: ClaudeSDKClient
    ) -> tuple[ResultMessage, str, Usage]:
        """Project SDK messages until the CLI exits; return the last result.

        Its usage covers all results: the CLI counts the tokens of each anew,
        its cost never.
        """
        terminal: ResultMessage | None = None
        output = ""
        usage = Usage()
        try:
            async for message in client.receive_messages():
                outcome = await self.handle_message(message)
                if self._failure is not None:
                    raise self._failure
                if outcome is not None:
                    terminal, output, counted = outcome
                    usage = replace(usage.merge(counted), cost=counted.cost)
                    if terminal.deferred_tool_use is None:
                        self._turns = 0
                    # The turn is over. With no background task left to wake
                    # the agent, later steers become a follow-up run and the
                    # SDK may close the CLI's stdin.
                    self._task_gate.turn_ended()
                    await self.bind_external_session(str(terminal.session_id or ""))
        except ResultError as exc:
            # The CLI deliberately exits nonzero after error_max_turns;
            # the SDK raises again after delivering its result message.
            if not _expected_max_turns_error(terminal, exc):
                raise
        if self._failure is not None:
            raise self._failure
        if terminal is None:
            raise RuntimeError("Claude Code stream ended without a result message")
        return terminal, output, usage

    async def _finish_run(
        self, terminal: ResultMessage, output: str, usage: Usage, launch: _Launch
    ) -> RunResult:
        """Close open steps, unless the turn goes on elsewhere; build the result."""
        await self.flush_stream_redactors()
        output = redact_text(output or "".join(self._root_text), self.event_secrets())
        cli_total_cost = usage.cost
        usage = self._per_run_usage(usage)
        handover = None
        if terminal.deferred_tool_use is not None:
            handover = await self._pause(terminal, usage, cli_total_cost)
        else:
            await self._settle_passed_calls(self.deferred.drain())
            await self._flush_open_steps(usage)
        return RunResult(
            output=output,
            steps=max(self._steps, int(terminal.num_turns or 0), 1),
            usage=usage,
            cost=usage.cost,
            finish_reason=_finish_reason(terminal),
            handover=handover,
            metadata={
                "harness_id": "claude",
                "external_session_id": str(terminal.session_id or launch.transcript),
                "cli_version": CLAUDE_CODE_CLI_VERSION,
                "sdk_version": CLAUDE_AGENT_SDK_VERSION,
                "model": self._model,
                "reasoning_effort": launch.effort,
                "context_sources": list(launch.composed.sources),
                "context_truncated": bool(launch.composed.truncated),
                CLI_TOTAL_COST_KEY: cli_total_cost,
            },
        )

    def _begin_ending(self) -> None:
        """Settle a turn that was cut off: it neither leaves nor fails again."""
        self._ending = True
        self.safe_point.close()
        self._native_file_snapshots.clear()

    async def _release_process(
        self, process: _RunProcess, run_error: BaseException | None
    ) -> None:
        """Disconnect the CLI and release the lease; fail if that is unconfirmed."""
        close_error = await self._close_run_process(
            process.client, process.transport, process.lease, run_error
        )
        if close_error is not None and run_error is None:
            raise RuntimeError(
                "Claude process cleanup could not be confirmed"
            ) from None
        if close_error is not None:
            log.error(
                "claude_process_cleanup_unconfirmed",
                exc_info=close_error,
                secret_safe=True,
            )
        self._clear_run_state()

    def _reset_run_state(self) -> None:
        """Start a run with empty projection, tool and subtask state."""
        options = self._options
        self._steps = 0
        # Root partial messages are enabled for every run (see SDK options).
        self.step_states = {"": StepState(streams_partials=options is not None)}
        self.tool_events = {}
        self._stream_redactors = {}
        self._pending_stream_text = {}
        self.early_queued_calls = {}
        self._projected_tool_calls = {}
        self.wire_to_registry = {}
        self.tool_results = {}
        self.tool_arguments = {}
        self._subtask_by_tool = {}
        self.agent_parent_tool = {}
        self.agent_depth = {}
        self._agent_kind = {}
        self.agent_type_raw = {}
        self.started_subtasks = set()
        self.finished_subtasks = set()
        self._subtask_terminal_status = {}
        self._subtask_terminal_summary = {}
        self.stopped_subagents = set()
        self.pending_task_tool_ids = set()
        self._workflow_runs = {}
        self._root_text = []
        self._root_reasoning = []
        self._child_text = {}
        self._bound_session_ids = set()
        self._task_gate.close()
        self._task_gate = self._new_task_gate()
        self.safe_point = SafePoint(options.pause if options else PauseGate())
        self.deferred = DeferredCalls()
        self._public_ids = {}
        self._sent_messages = []
        self._withdrawing = asyncio.Lock()
        self._resumed = None
        self._usage_before = Usage()
        self._turns = 0
        self._begun_entries = 0
        self._transcript_bytes = 0
        self._hook_answers = {}
        self._failure = None
        self._ending = False

    def _clear_run_state(self) -> None:
        """Drop run-scoped references once the CLI process has been released."""
        self._task_gate.close()
        self._native_file_snapshots.clear()
        self._options = None
        self._agent = None
        self._bridge = None
        self._client = None
        self._plugin_server = None
        self.wire_to_registry.clear()
        self.tool_events.clear()
        self.tool_results.clear()
        self.tool_arguments.clear()
        self.managed_skill_names.clear()
