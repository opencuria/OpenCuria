"""Pause a Claude turn at a tool call and go on with it in another worker.

The hook of a call answers ``defer`` when the turn is to leave. The CLI then ends
with that call open in its transcript; resumed without a message, it asks for the
call again under the same id. What the chat shows of it goes on, too.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import structlog
from claude_agent_sdk import ClaudeSDKClient, ResultMessage
from typing_extensions import override

from apps.harness.contracts.handover import SKIPPED_CALL_OUTPUT, HandoverFailedError
from apps.harness.json_types import JsonObject, dict_items
from apps.harness.providers.base import Usage
from apps.harness.redaction import redact_text

from .carry import ClaudeState, open_turn, pack_turn
from .deferred_calls import (
    MAX_DEFERRALS,
    DeferredCall,
    DeferredCalls,
)
from .engine_base import ClaudeEngineBase
from .events import QueuedCall, SentMessage, StepState
from .runtime_state import MAX_RESTORED_TRANSCRIPT_BYTES
from .sdk_internals import cancel_queued_message
from .transcript import is_complete, json_line
from .transcript_media import strip_transcript_media

log = structlog.get_logger(__name__)

#: Up to this size of its transcripts a turn moves. The rest of what can be restored
#: is for what the CLI has yet to report: it does so some time after it wrote an
#: entry, and the calls it puts off add more.
MAX_MOVED_TRANSCRIPT_BYTES = MAX_RESTORED_TRANSCRIPT_BYTES - 4 * 1024 * 1024

#: States of a user message the model has or gets with the next result.
_TAKEN = frozenset({"started", "completed"})


class ClaudeHandover(ClaudeEngineBase):
    """Pausing and continuing turns of :class:`ClaudeEngine`."""

    @override
    def public_id(self, call_id: str) -> str:
        return self._public_ids.get(call_id, call_id)

    def _observe_frame(self, frame: Mapping[str, Any]) -> None:
        """Read a line of the CLI before the SDK acts on it."""
        self.safe_point.observe(frame)
        if frame.get("type") == "transcript_mirror":
            entries = map(strip_transcript_media, dict_items(frame.get("entries")))
            self._transcript_grew(sum(len(json_line(entry)) for entry in entries))
        if frame.get("type") == "command_lifecycle" and frame.get("state") in _TAKEN:
            self._sent_messages = [
                item
                for item in self._sent_messages
                if item.uuid != frame.get("command_uuid")
            ]

    # -- Pausing ---------------------------------------------------------------

    @override
    def _transcript_grew(self, size: int) -> None:
        before = self._transcript_bytes
        self._transcript_bytes += size
        if before <= MAX_MOVED_TRANSCRIPT_BYTES < self._transcript_bytes:
            log.warning("claude_transcript_too_large_to_move")
            self.safe_point.stay()

    @override
    async def put_off(self, call_id: str, wire: str, identity: str) -> None:
        # Shown before it is put off, or its place in the stream shows it later.
        await self.await_tool_projection(call_id, None)
        state = self.tool_events.pop(call_id, None)
        known = self.deferred.find(call_id, wire, identity)
        if state is None and known is None and call_id not in self.early_queued_calls:
            await self._queue_early(call_id, wire, parent="")
        queued = self.early_queued_calls.pop(call_id, None)
        self.tool_arguments.pop(call_id, None)
        self.pending_task_tool_ids.discard(call_id)
        root = self.step_states[""]
        root.active_calls.discard(call_id)
        if state is not None:
            call = DeferredCall(
                call_id,
                self.public_id(call_id),
                wire,
                identity,
                state["tool"],
                state["step"],
                queued=True,
                asked=bool(state.get("asked")),
                started=bool(state["started"]),
            )
        elif known is not None:
            self.deferred.remove(known)
            call = replace(known, identity=identity, deferrals=known.deferrals + 1)
        else:
            shown = queued or QueuedCall(wire, root.step, "")
            call = DeferredCall(
                call_id,
                call_id,
                wire,
                identity,
                shown.tool,
                shown.step,
                queued=queued is not None,
            )
        self.deferred.add(call)
        if call.deferrals > MAX_DEFERRALS:
            self._failure = HandoverFailedError("Claude Code does not pause")
        await self._withdraw_messages()

    @override
    async def ran_anyway(self, call_id: str, output: str) -> None:
        call = self.deferred.take(call_id)
        if call is not None:
            log.warning("claude_deferral_ignored", tool=call.tool)
            await self._complete(call, redact_text(output, self.event_secrets()))

    async def _withdraw_messages(self) -> None:
        """Take back what the CLI has not read yet of the user's messages.

        One it still holds would begin a new turn and drop the deferred call.
        """
        client = self._client
        if client is None:
            return
        async with self._withdrawing:
            for item in list(self._sent_messages):
                if not item.uuid:
                    continue
                kept_back = await cancel_queued_message(client, item.uuid)
                if not kept_back and item in self._sent_messages:
                    self._sent_messages.remove(item)
                item.uuid = ""

    async def _pause(
        self, terminal: ResultMessage, usage: Usage, cli_cost: float
    ) -> JsonObject:
        """Return the state from which another worker continues the turn.

        Raises:
            HandoverFailedError: When the CLI ended without what resuming needs.
        """
        deferred = terminal.deferred_tool_use
        pending = self.deferred.take(deferred.id) if deferred is not None else None
        if pending is None or not self.safe_point.leaving:
            raise HandoverFailedError("Claude Code paused at an unknown call")
        transcript = str(terminal.session_id or "")
        if not await self._is_transcript_complete(transcript, pending.id):
            raise HandoverFailedError("its transcript is incomplete")
        root = self.step_states[""]
        finished = root.finished_usage
        for scope, step in list(self.step_states.items()):
            if scope:
                # A subagent's last step ends with the CLI that ran it.
                await self._finish_step(scope)
                finished = finished.merge(step.finished_usage)
        options = self._options
        state = ClaudeState(
            transcript=transcript,
            pending=pending,
            step=root.step,
            message_id=root.current_message_id,
            message_usage=root.usage_by_message.get(root.current_message_id, Usage()),
            finished_usage=finished,
            usage=usage,
            cli_cost=cli_cost,
            turns=self._turns,
            refused=[call for call in self.deferred if call.queued],
            once_approved=sorted(options.once_approved) if options else [],
            arrived=[item.entry for item in self._sent_messages],
            skills=sorted(self.managed_skill_names),
        )
        return pack_turn(state)

    async def _is_transcript_complete(self, transcript: str, call_id: str) -> bool:
        """Read back what the next worker will restore the CLI from."""
        store = self.session_store
        if store is None or not transcript:
            return False
        entries = await store.load(
            {"project_key": self._project_key, "session_id": transcript}
        )
        return bool(entries) and is_complete(entries, self._begun_entries, call_id)

    # -- Continuing ------------------------------------------------------------

    def _continue_turn(self) -> None:
        """Put the projection back to where another worker paused the turn."""
        options = self._options
        if options is None or options.resume is None:
            return
        state = self._resumed = open_turn(options.resume, self.external_session_id)
        options.once_approved = set(state.once_approved)
        self._steps = state.step
        self._cost_baseline = state.cli_cost
        self._usage_before = state.usage
        self._turns = state.turns
        self.step_states[""] = StepState(
            step=state.step,
            started=True,
            streams_partials=True,
            current_message_id=state.message_id,
            usage_by_message={state.message_id: state.message_usage},
            finished_usage=state.finished_usage,
        )
        self.managed_skill_names = set(state.skills)
        self.deferred = DeferredCalls([state.pending, *state.refused])
        self._sent_messages = [SentMessage(entry) for entry in state.arrived]
        # The CLI does not stream the message of the call again.
        self._mark_tool_projected(state.pending.id)

    async def _expect_deferred_call(self, client: ClaudeSDKClient) -> None:
        """Check that the resumed CLI goes on; without its call it would idle.

        Raises:
            HandoverFailedError: When it lost the deferred call.
        """
        if self._resumed is None:
            return
        info = await client.get_server_info()
        if not (info or {}).get("resumes_deferred_tool"):
            raise HandoverFailedError("Claude Code lost the call to continue with")

    @override
    def call_back(self, call_id: str, wire: str, identity: str) -> DeferredCall | None:
        call = self.deferred.find(call_id, wire, identity)
        if call is None:
            return None
        self.deferred.remove(call)
        if call.queued:
            self._public_ids[call_id] = call.public_id
            self.early_queued_calls[call_id] = QueuedCall(call.tool, call.step, "")
        return call

    # -- Ending ----------------------------------------------------------------

    @override
    async def _settle_passed_calls(self, calls: list[DeferredCall]) -> None:
        """Close the calls the model did not ask for again; they are no failure."""
        for call in calls:
            await self._complete(call, SKIPPED_CALL_OUTPUT)

    async def _complete(self, call: DeferredCall, output: str) -> None:
        """Close a call the chat shows without a call of the CLI's own."""
        if call.queued:
            await self._send(
                {
                    "type": "tool_completed",
                    "step": call.step,
                    "call_id": call.public_id,
                    "tool": call.tool,
                    "output": output[:100000],
                    "attachments": [],
                }
            )

    @override
    async def _fail_open_calls(self, reason: str) -> None:
        """Close the calls the chat shows and no hook has taken up."""
        open_calls = [
            (call.public_id, call.tool, call.step, "")
            for call in self.deferred.drain()
            if call.queued
        ]
        open_calls += [
            (call_id, call.tool, call.step, call.parent)
            for call_id, call in self.early_queued_calls.items()
        ]
        self.early_queued_calls.clear()
        for call_id, tool, step, parent in open_calls:
            await self.publish(
                {
                    "type": "tool_error",
                    "step": step,
                    "call_id": call_id,
                    "tool": tool,
                    "error": reason,
                },
                parent_tool_use_id=parent or None,
            )
