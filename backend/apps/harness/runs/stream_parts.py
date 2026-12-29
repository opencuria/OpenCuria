"""Write a streaming answer into its text and reasoning parts.

Which part of a run is open is kept in its run context (``text_part_id``,
``reasoning_part_id``), so that a run goes on in the same part wherever it is.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from functools import partial
from typing import Any

from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from common.database_outages import outlast_outage_sync

from .stream_buffer import StreamChunk, utf16_length

_SLOTS = {"text": "text_part_id", "reasoning": "reasoning_part_id"}


class StreamParts:
    """Opens, extends and completes the running stream part of each run."""

    def __init__(
        self,
        *,
        messages: type[HarnessMessageRepository],
        parts: type[HarnessPartRepository],
        run_context: Callable[[str], dict[str, Any]],
    ) -> None:
        """Bind the repositories and the run-context lookup."""
        self.messages = messages
        self.parts = parts
        self._run_context = run_context

    async def store(self, chunk: StreamChunk) -> str:
        """Append a chunk to its running part and return the part's id.

        A change between text and reasoning first completes the other running
        part, so the two never merge; ``step_finish`` and every new tool,
        subtask, patch, agent or compaction part complete both. The run's
        ``write_guard``, if any, raises once this worker may no longer write.
        """
        run_ctx = self._run_context(str(chunk.session.id))
        if (guard := run_ctx.get("write_guard")) is not None:
            await guard()
        for kind, other in _SLOTS.items():
            if kind != chunk.kind:
                await self._complete(run_ctx.pop(other, None))
        slot = _SLOTS[chunk.kind]
        part_id: str | None = run_ctx.get(slot)
        if part_id is None:
            part_id = str(uuid.uuid4())
            await outlast_outage_sync(
                partial(
                    self.parts.create,
                    message_id=chunk.assistant.id,
                    id=part_id,
                    type=chunk.kind,
                    state="running",
                    meta={"step": chunk.step},
                )
            )
            run_ctx[slot] = part_id
            run_ctx["stream_end"] = (part_id, 0)
        chunk.offset = await self._end_of(run_ctx, part_id)
        if chunk.kind == "text":
            await outlast_outage_sync(
                partial(
                    self.messages.append_content,
                    chunk.assistant,
                    chunk.text,
                    text_part_id=part_id,
                )
            )
        else:
            await outlast_outage_sync(
                self.parts.append_output_by_id, part_id, chunk.text
            )
        run_ctx["stream_end"] = (part_id, chunk.offset + utf16_length(chunk.text))
        return part_id

    async def close(self, session_id: str) -> None:
        """Complete the run's open parts; what is streamed next opens new ones."""
        run_ctx = self._run_context(session_id)
        for slot in _SLOTS.values():
            await self._complete(run_ctx.pop(slot, None))

    async def _end_of(self, run_ctx: dict[str, Any], part_id: str) -> int:
        """Return where the output of the open part *part_id* ends.

        The database is only asked for a part another worker began.
        """
        known_id, end = run_ctx.get("stream_end", ("", 0))
        if known_id == part_id:
            return int(end)
        part = await outlast_outage_sync(self.parts.get_by_id, part_id)
        return utf16_length(part.output) if part is not None else 0

    async def _complete(self, part_id: str | None) -> None:
        """Mark a persisted part completed if it still exists."""
        if part_id is None:
            return
        part = await outlast_outage_sync(self.parts.get_by_id, part_id)
        if part is not None:
            await outlast_outage_sync(self.parts.mark_state, part, "completed")
