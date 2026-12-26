"""Rebuild provider transcripts from persisted session messages and parts.

This service owns checkpoint selection, bounded loading and ordered replay.
Repositories own the ORM reads; callers own run admission and task scheduling.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from itertools import islice
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.compaction import CHECKPOINT_PREFIX
from apps.harness.json_types import dict_items, is_object
from apps.harness.media.attachments import (
    build_tool_message_content,
    stored_tool_attachments,
)
from apps.harness.models.sessions import HarnessPart, HarnessSession
from apps.harness.providers.base import LLMMessage
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.tools.truncate import truncate_tool_output

# Bound raw tool-output retention while amortizing queries and executor hops.
HISTORY_PART_BATCH_SIZE = 8


def _tool_part_attachments(part: HarnessPart) -> list[dict[str, Any]]:
    """Return persisted attachment dicts from a tool ``HarnessPart``."""
    meta: object = getattr(part, "meta", None) or {}
    if not is_object(meta):
        return []
    return dict_items(meta.get("attachments", []))


@dataclass(frozen=True)
class _Checkpoint:
    """Where provider replay resumes after the latest compaction."""

    summary: str = ""
    from_position: int = 0
    tail_id: uuid.UUID | None = None


def _tool_call(part: HarnessPart) -> dict[str, Any]:
    tool_input = dict(part.input or {})
    raw_args = tool_input.get("arguments", "")
    if isinstance(raw_args, dict):
        raw_args = json.dumps(raw_args)
    return {
        "id": part.call_id,
        "name": str(tool_input.get("tool", "") or part.title or "tool"),
        "arguments": str(raw_args or "{}"),
    }


def _tool_result(part: HarnessPart) -> LLMMessage:
    clipped = truncate_tool_output(part.output or "")
    attachments = stored_tool_attachments(_tool_part_attachments(part))
    return LLMMessage(
        role="tool",
        content=build_tool_message_content(clipped.content, attachments),
        tool_call_id=part.call_id,
    )


class _AssistantReplay:
    """Rebuild one assistant turn's provider messages from its ordered parts.

    Turns come from ordered parts, not the flattened message content: a
    response can hold text, tools, more text and more tools, and provider
    replay keeps these segments in the persisted timeline order.
    """

    def __init__(self, message_id: str) -> None:
        self.message_id = message_id
        self.messages: list[LLMMessage] = []
        self._text = ""
        self._calls: list[HarnessPart] = []

    def add(self, part: HarnessPart) -> None:
        if part.type == "text" and part.output:
            if self._calls:
                self.flush()
            self._text += part.output
        elif part.type == "steer" and part.output:
            # A message the user sent while the turn was running sits between
            # the answer segments that surround it.
            self.flush()
            self.messages.append(
                LLMMessage(
                    role="user",
                    content=part.output,
                    message_id=self.message_id,
                    skill_context=str((part.meta or {}).get("skill_context") or ""),
                )
            )
        elif (
            part.type == "tool"
            and part.state in ("completed", "error")
            and part.call_id
        ):
            self._calls.append(part)

    def flush(self) -> None:
        if not self._text and not self._calls:
            return
        self.messages.append(
            LLMMessage(
                role="assistant",
                content=self._text or None,
                tool_calls=[_tool_call(part) for part in self._calls],
                message_id=self.message_id,
            )
        )
        self.messages.extend(_tool_result(part) for part in self._calls)
        self._text = ""
        self._calls = []


def _replay_assistant(message_id: str, parts: list[HarnessPart]) -> list[LLMMessage]:
    replay = _AssistantReplay(message_id)
    for part in parts:
        replay.add(part)
    replay.flush()
    return replay.messages


class ProviderHistoryService:
    """Project persisted conversations into provider messages without running them."""

    def __init__(
        self,
        *,
        messages: type[HarnessMessageRepository] | None = None,
        parts: type[HarnessPartRepository] | None = None,
    ) -> None:
        """Inject the same persistence ports used by the session lifecycle."""
        self.messages = messages or HarnessMessageRepository
        self.parts = parts or HarnessPartRepository

    def last_assistant_step_tokens(
        self, session_id: uuid.UUID, exclude_message_id: uuid.UUID
    ) -> tuple[int, int, int]:
        """Return last-step prompt/completion/total from the prior assistant turn."""
        prev = self.messages.get_latest_assistant(
            session_id, exclude_id=exclude_message_id
        )
        if prev is None:
            return 0, 0, 0
        part = self.parts.get_latest_for_message(prev.id, part_type="step-finish")
        if part is not None:
            tokens = dict(dict(part.meta or {}).get("tokens") or {})
            return (
                int(tokens.get("prompt_tokens", 0) or 0),
                int(tokens.get("completion_tokens", 0) or 0),
                int(tokens.get("total_tokens", 0) or 0),
            )
        message_tokens = dict(prev.tokens or {})
        return (
            int(message_tokens.get("prompt", 0) or 0),
            int(message_tokens.get("completion", 0) or 0),
            int(message_tokens.get("total", 0) or 0),
        )

    async def build(
        self,
        session: HarnessSession,
        *,
        exclude_message_id: uuid.UUID | None = None,
        exclude_user_message_id: uuid.UUID | None = None,
        exclude_message_ids: list[uuid.UUID] | None = None,
    ) -> list[LLMMessage]:
        """Build provider history from persisted messages and parts.

        When a completed compaction part exists, only the checkpoint summary
        plus messages from ``tail_start_id`` onward are sent to the provider
        (OpenCode ``filterCompacted`` equivalent). Full history stays in the DB.
        Assistant responses come only from ordered parts; empty shells and
        compaction-only messages emit no assistant turn.
        """
        excluded_ids = {
            message_id
            for message_id in (
                exclude_message_id,
                exclude_user_message_id,
                *(exclude_message_ids or []),
            )
            if message_id is not None
        }
        checkpoint = await self._checkpoint(session.id, excluded_ids)
        stored = await sync_to_async(self.messages.list_for_history)(
            session.id,
            from_position=checkpoint.from_position,
            from_message_id=checkpoint.tail_id,
            exclude_message_ids=excluded_ids,
        )
        history: list[LLMMessage] = []
        if checkpoint.summary:
            history.append(
                LLMMessage(
                    role="user",
                    content=f"{CHECKPOINT_PREFIX}\n{checkpoint.summary}",
                )
            )
        assistant_ids = iter(
            message.id for message in stored if message.role == "assistant"
        )
        parts_by_message: dict[uuid.UUID, list[HarnessPart]] = {}
        for message in stored:
            if message.role == "user":
                history.append(
                    LLMMessage(
                        role="user",
                        content=message.history_content,
                        message_id=str(message.id),
                        skill_context=message.skill_context,
                    )
                )
                continue
            if message.role != "assistant":
                continue
            if not parts_by_message:
                parts_by_message = await sync_to_async(
                    self.parts.history_parts_by_message
                )(list(islice(assistant_ids, HISTORY_PART_BATCH_SIZE)))
            else:
                # Keep cancellation and scheduling points between assistant replays.
                await asyncio.sleep(0)
            history.extend(
                _replay_assistant(str(message.id), parts_by_message.pop(message.id))
            )
        return history

    async def _checkpoint(
        self, session_id: uuid.UUID, excluded_ids: set[uuid.UUID]
    ) -> _Checkpoint:
        """Resolve the latest compaction before loading any message bodies.

        Only scoped positions are read. The unique (session, position) key
        defines the same suffix as slicing the complete ordered transcript.
        """
        checkpoint = await sync_to_async(self.parts.get_latest_completed_compaction)(
            session_id, exclude_message_ids=excluded_ids
        )
        if checkpoint is None:
            return _Checkpoint()
        raw_tail = str((checkpoint.meta or {}).get("tail_start_id", "") or "").strip()
        try:
            tail_id: uuid.UUID | None = uuid.UUID(raw_tail)
        except ValueError:
            tail_id = None
        return _Checkpoint(
            summary=str(checkpoint.output or "").strip(),
            from_position=checkpoint.message_position,
            tail_id=tail_id,
        )
