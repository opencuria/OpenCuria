"""Session and run state the parts of the Claude engine share.

:class:`~.engine.ClaudeEngine` is composed of parts: SDK message, stream and
tool projection, the tool surface, prompt input, session files and teardown.
Each part reads and updates the state declared here and calls operations that
another part implements; declaring both makes that contract explicit.
"""

from __future__ import annotations

import abc
import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, StreamEvent
from claude_agent_sdk.types import SessionStore

from apps.harness.agents.definitions import AgentDefinition
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage, Usage
from apps.harness.redaction import StreamingRedactor
from apps.harness.tools.base import ToolRegistry

from .background_tasks import BackgroundTaskGate
from .carry import ClaudeState
from .deferred_calls import DeferredCall, DeferredCalls
from .events import SentMessage, WorkflowRun
from .message_projection import FileSnapshot, NativeFileChangeTracker
from .permissionbridge import PermissionBridge
from .ports import ClaudeEnginePort
from .runtime_state import ClaudeRuntimeState
from .sdk_server import DynamicSdkServer

#: Stream block key: (scope, API message id, content index, field name).
StreamKey = tuple[str, str, int, str]
#: Persists the engine state of a validated external transcript id.
BindingCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
#: Provisions a runtime artifact: (workspace id, artifact, version) -> result.
ArtifactEnsurer = Callable[..., Awaitable[object]]


class ClaudeEngineBase(ClaudeEnginePort, abc.ABC):
    """State and cross-part operations of one Claude engine (see module doc)."""

    # Session ports and configuration.
    tools: ToolRegistry
    auth_env: dict[str, str]
    external_session_id: str
    session_store: SessionStore | None
    on_binding: BindingCallback | None
    evaluator: PermissionEvaluator
    _artifact_ensurer: ArtifactEnsurer | None
    #: Cumulative CLI cost restored on ``--resume`` (subtracted per run).
    _cost_baseline: float
    _runtime_state: ClaudeRuntimeState
    _native_file_change_tracker: NativeFileChangeTracker

    # Run configuration, set when a run starts.
    _options: RunOptions | None
    _agent: AgentDefinition | None
    _bridge: PermissionBridge | None
    _mode: str
    _model: str
    _project_key: str
    #: Managed state directory of the run in the workspace.
    _managed_root: str
    _client: ClaudeSDKClient | None
    _sdk_server: DynamicSdkServer
    _plugin_server: DynamicSdkServer | None
    _sdk_calls_in_flight: dict[str, int]
    _plugin_tools_pending: bool
    #: Wire name by registry name, per in-process MCP server.
    _sdk_server_tools: dict[str, dict[str, str]]
    _image_history: list[LLMMessage]
    _native_file_snapshots: dict[str, FileSnapshot]
    #: Holds the CLI's input open while a background task may wake the agent.
    _task_gate: BackgroundTaskGate

    # Projection state of the run.
    _steps: int
    _subtask_by_tool: dict[str, str]
    _agent_kind: dict[str, str]
    _subtask_terminal_status: dict[str, str]
    _subtask_terminal_summary: dict[str, str]
    _workflow_runs: dict[str, WorkflowRun]
    _root_text: list[str]
    _root_reasoning: list[str]
    _stream_redactors: dict[StreamKey, StreamingRedactor]
    _pending_stream_text: dict[StreamKey, str]
    #: Calls and subagents that the projector has reached, or a hook waits for.
    _projected_tool_calls: dict[str, asyncio.Event]
    _child_text: dict[str, str]
    _bound_session_ids: set[str]

    # Pausing the turn and going on with it in another worker.
    deferred: DeferredCalls
    #: Ids the chat knows calls by that came back under a new one.
    _public_ids: dict[str, str]
    #: Messages of the user that the model may not have yet.
    _sent_messages: list[SentMessage]
    #: One hook at a time takes messages back from the CLI.
    _withdrawing: asyncio.Lock
    #: The state the turn goes on from (None when it began here).
    _resumed: ClaudeState | None
    #: What the turn used in the workers before this one.
    _usage_before: Usage
    #: Messages of the model that count against its limit.
    _turns: int
    #: Transcript entries the CLI process started from.
    _begun_entries: int
    #: What another worker would have to restore of the conversation.
    _transcript_bytes: int
    #: MCP results of calls that ran while their hook was open.
    _hook_answers: dict[str, dict[str, Any]]
    #: Ends the turn at the CLI's next message.
    _failure: Exception | None
    #: The turn settles; what cannot be delivered now is only logged.
    _ending: bool

    @abc.abstractmethod
    def _transcript_grew(self, size: int) -> None:
        """Count *size* more bytes that another worker would have to restore."""

    @abc.abstractmethod
    async def _settle_passed_calls(self, calls: list[DeferredCall]) -> None:
        """Close the deferred calls the model did not ask for again."""

    @abc.abstractmethod
    async def _fail_open_calls(self, reason: str) -> None:
        """Close the calls the chat shows and no hook has taken up."""

    @abc.abstractmethod
    async def _send(self, event: dict[str, Any]) -> None:
        """Forward a root event to the run's observer."""

    @abc.abstractmethod
    async def _notify_owner(self, lease: DesktopLease, phase: str) -> None:
        """Publish runner lease ownership to the run owner."""

    @abc.abstractmethod
    async def _emit_partial(self, message: StreamEvent) -> None:
        """Project one partial stream event."""

    @abc.abstractmethod
    async def _emit_assistant(self, message: AssistantMessage) -> None:
        """Project one complete assistant message."""

    @abc.abstractmethod
    async def _finish_step(
        self,
        scope: str,
        usage: Usage | None = None,
        *,
        flush_redactors: bool = True,
    ) -> None:
        """Close the open step of a scope."""

    @abc.abstractmethod
    def _mark_tool_projected(self, call_id: str) -> None:
        """Record that the stream projection reached a tool call."""

    @abc.abstractmethod
    async def _queue_stream_tool(
        self, *, parent: str, call_id: str, source_name: str
    ) -> None:
        """Queue a native tool call at its stream position."""

    @abc.abstractmethod
    async def _queue_early(
        self, call_id: str, source_name: str, *, parent: str
    ) -> None:
        """Show a call whose arguments are not known or do not count yet."""

    @abc.abstractmethod
    async def _finalize_abandoned_tools(self, reason: str) -> None:
        """Close every tool call that can no longer complete."""

    @abc.abstractmethod
    async def _native_post_tool(self, call_id: str, state: dict[str, Any]) -> None:
        """Publish the patch of a completed native file edit."""

    @abc.abstractmethod
    def _safe_error_text(self, error: object, *, limit: int = 4000) -> str:
        """Return bounded, redacted error text."""

    @abc.abstractmethod
    async def close_workflow(self, workflow: str, status: str, summary: str) -> None:
        """End a Workflow run and settle its agents."""

    @abc.abstractmethod
    async def finish_sdk_subtask(
        self, task: str, tool: str, status: str, summary: str
    ) -> None:
        """Emit the terminal event of a subtask."""
