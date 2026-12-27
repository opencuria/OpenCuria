"""The surface of the Claude engine its tool hooks and permission bridge use.

The hooks and the bridge run inside SDK callbacks: they read and update the
engine's tool, step and subagent state and drive its tool lifecycle. These
protocols name exactly that surface, so both stay independent of the engine's
composition.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.tools.base import ToolResult

from .deferred_calls import DeferredCall
from .events import QueuedCall, StepState
from .safe_point import SafePoint


class SubagentIdentities(Protocol):
    """SDK-confirmed subagent identities and the tool calls they belong to."""

    #: Pending and running tool calls by call id (harness event state).
    tool_events: dict[str, dict[str, Any]]
    #: Parent Task/Agent call of each admitted subagent id.
    agent_parent_tool: dict[str, str]
    #: Canonical (or raw, until admitted) subagent type by agent id.
    agent_type_raw: dict[str, str]
    #: Delegation depth by admitted agent id.
    agent_depth: dict[str, int]
    started_subtasks: set[str]
    finished_subtasks: set[str]


class ClaudeEnginePort(SubagentIdentities, Protocol):
    """Engine state and tool lifecycle operations of one Claude run."""

    accessor: WorkspaceAccessor
    #: Working directory of the run inside the workspace.
    cwd: str
    #: Only an ultracode run offers the root Workflow tool.
    ultracode: bool
    tool_arguments: dict[str, dict[str, Any]]
    tool_results: dict[str, ToolResult]
    #: Registry tool name by MCP wire name.
    wire_to_registry: dict[str, str]
    #: Task/Agent calls that may still start a subagent.
    pending_task_tool_ids: set[str]
    #: Native calls the stream projected before their hook arrived.
    early_queued_calls: dict[str, QueuedCall]
    stopped_subagents: set[str]
    managed_skill_names: set[str]
    #: Step state by scope ("" is the root, else the parent tool call id).
    step_states: dict[str, StepState]
    #: Where the turn may leave this worker.
    safe_point: SafePoint

    def public_id(self, call_id: str) -> str:
        """Return the id under which the chat knows a call of the CLI."""
        ...

    def call_back(self, call_id: str, wire: str, identity: str) -> DeferredCall | None:
        """Take up a call of the main agent that was put off before, if it is one."""
        ...

    async def put_off(self, call_id: str, wire: str, identity: str) -> None:
        """Record a call of the main agent that the CLI is told to defer."""
        ...

    async def ran_anyway(self, call_id: str, output: str) -> None:
        """Complete a call that ran although the CLI was told to defer it."""
        ...

    async def ask_in_hook(self, call_id: str, *, repeated: bool) -> None:
        """Run a call of the question tool whose hook is still open.

        The user's answers are the result of the call once the CLI makes it.
        """
        ...

    def event_secrets(self) -> tuple[str, ...]:
        """Return the run's credential values that events must not contain."""
        ...

    @staticmethod
    def event_arguments(source_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Normalize native tool arguments for harness events."""
        ...

    async def publish(
        self, event: dict[str, Any], *, parent_tool_use_id: str | None = None
    ) -> None:
        """Send an event to the root run or to the parent task's child sink."""
        ...

    async def start_new_step(self, parent_tool_use_id: str | None = None) -> int:
        """Open (or keep) the step of a scope and return its number."""
        ...

    async def flush_stream_redactors(self, *, parent: str | None = None) -> None:
        """Emit buffered stream text before tool events of a scope."""
        ...

    async def await_tool_projection(self, call_id: str, parent: str | None) -> None:
        """Wait (bounded) until the stream projection reached a tool call."""
        ...

    async def await_subagent(self, agent_id: str) -> None:
        """Wait (bounded) until the chat shows a subagent that may be starting."""
        ...

    async def start_tool(self, call_id: str, *, parent_id: str | None) -> None:
        """Mark an allowed tool call as running."""
        ...

    async def finish_tool_completed(
        self,
        call_id: str,
        output: str,
        *,
        parent_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> None:
        """Close a tool call with its output."""
        ...

    async def finish_tool_error(
        self, call_id: str, error: str, *, parent_id: str | None
    ) -> None:
        """Close a tool call with an error."""
        ...

    async def native_pre_tool(
        self,
        call_id: str,
        source_tool: str,
        *,
        arguments: dict[str, Any] | None = None,
    ) -> None:
        """Snapshot the file a native edit is about to change."""
        ...

    def clear_native_snapshot(self, call_id: str) -> None:
        """Drop the pre-edit snapshot of a call."""
        ...

    async def send_todos(self, call: Mapping[str, Any]) -> None:
        """Publish the todo list a finished TodoWrite call wrote."""
        ...

    async def start_subtask(
        self,
        task: str,
        tool: str,
        description: str,
        *,
        task_type: str = "",
        agent_type: str | None = None,
    ) -> None:
        """Admit a native agent delegation as a subtask."""
        ...

    async def start_workflow_agent(self, agent_id: str) -> None:
        """Admit an agent of the running Workflow call."""
        ...
