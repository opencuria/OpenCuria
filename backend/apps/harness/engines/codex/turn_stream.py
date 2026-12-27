"""Project one Codex turn's text, usage, plan and items into harness events."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from apps.harness.providers.base import Usage
from apps.harness.redaction import StreamingRedactor

from .carry import CodexState
from .events import CodexEventProjector

#: Bounds for streamed and completed item text (per item and per turn).
MAX_ITEM_TEXT_BYTES = 4 * 1024 * 1024
MAX_TURN_TEXT_BYTES = 16 * 1024 * 1024
MAX_TURN_ITEMS = 4096

_TEXT_DELTAS = {
    "item/agentMessage/delta",
    "item/reasoning/textDelta",
    "item/reasoning/summaryTextDelta",
}

#: Codex plan step states whose name differs from the todo status.
_PLAN_STATUSES = {"inProgress": "in_progress", "completed": "completed"}


def token_usage(value: object) -> Usage | None:
    """Read an inclusive token snapshot from the pinned app-server protocol."""
    keys = ("inputTokens", "outputTokens", "totalTokens")
    if not isinstance(value, dict) or not all(
        type(value.get(key)) is int and value[key] >= 0 for key in keys
    ):
        return None
    return Usage(
        prompt_tokens=value["inputTokens"],
        completion_tokens=value["outputTokens"],
        total_tokens=value["totalTokens"],
    )


class CodexTurnStream:
    """Accumulate one root turn's streamed text, usage and items.

    *usage_total* is the thread's cumulative token snapshot when the turn
    starts; later snapshots are absolute totals, so the turn's own usage is
    their difference to this baseline. A turn *resumed* from another worker goes
    on with the usage and the text it had there.
    """

    def __init__(
        self,
        *,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        projector: CodexEventProjector,
        secret_values: list[str],
        usage_total: dict[str, Any] | None = None,
        resumed: CodexState | None = None,
    ) -> None:
        self.send = send
        self.projector = projector
        self.secret_values = secret_values
        self.items: dict[str, dict[str, str]] = {}
        self.streamed: dict[str, str] = {}
        self.redactors: dict[str, StreamingRedactor] = {}
        self.total_text_bytes = 0
        self.usage = resumed.usage if resumed else Usage()
        self._counts = True
        self.count_from(usage_total or {})
        self.output_before = resumed.output if resumed else ""
        #: Text only shows once it is complete: the turn leaves, and the model
        #: writes again elsewhere what it did not finish here.
        self.whole_text_only = False
        self.context_usage: dict[str, int] = {}

    def count_from(self, total: dict[str, Any]) -> None:
        """Count what the turn uses from here on from the thread's *total*."""
        before, used = token_usage(total) or Usage(), self.usage
        self.usage_total = total
        self.usage_baseline = Usage(
            prompt_tokens=before.prompt_tokens - used.prompt_tokens,
            completion_tokens=before.completion_tokens - used.completion_tokens,
            total_tokens=before.total_tokens - used.total_tokens,
        )

    def leave(self, unreported: Iterable[Usage]) -> None:
        """Add what Codex has yet to report; it may or may not do so any more."""
        for usage in unreported:
            self.usage = self.usage.merge(usage)
        self._counts = False

    def output(self) -> str:
        """Return the turn's final agent message text."""
        return self.output_before + "".join(
            value["text"]
            for value in self.items.values()
            if value["type"] == "agentMessage"
        )

    def step_finish_event(self) -> dict[str, Any]:
        """Return the turn's ``step_finish`` event with usage and context."""
        return {
            "type": "step_finish",
            "step": 1,
            "tokens": {
                "prompt_tokens": self.usage.prompt_tokens,
                "completion_tokens": self.usage.completion_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "cost": 0.0,
            **({"context": self.context_usage} if self.context_usage else {}),
        }

    async def notification(self, method: str, params: dict[str, Any]) -> None:
        """Project one current-turn text, item or token-usage notification."""
        if method in _TEXT_DELTAS:
            if self.whole_text_only:
                return
            key = params.get("itemId")
            text = params.get("delta")
            if isinstance(key, str) and isinstance(text, str):
                field = "text" if method == "item/agentMessage/delta" else "reasoning"
                await self._delta(key, text, field)
        elif method in {"item/started", "item/completed"}:
            await self.item(
                params.get("item") or {}, completed=method == "item/completed"
            )
        elif method == "thread/tokenUsage/updated":
            snapshot = params.get("tokenUsage")
            if isinstance(snapshot, dict) and self._counts:
                await self._token_usage(snapshot)
        # ``turn/diff/updated`` is a cumulative snapshot, repeated even after
        # the final answer. Native fileChange items already project each edit
        # with its file path and call ID in execution order.

    async def _delta(self, key: str, text: str, field: str) -> None:
        """Stream a redacted text or reasoning delta within the size bounds."""
        accumulated = self.streamed.get(key, "") + text
        if len(accumulated.encode()) > MAX_ITEM_TEXT_BYTES:
            raise ValueError("Codex item text exceeds limit")
        self.total_text_bytes += len(text.encode())
        if self.total_text_bytes > MAX_TURN_TEXT_BYTES:
            raise ValueError("Codex aggregate text exceeds limit")
        self.streamed[key] = accumulated
        redactor = self.redactors.setdefault(key, StreamingRedactor(self.secret_values))
        visible = redactor.push(text)
        if visible:
            await self.send(
                {"type": "part_updated", "step": 1, "delta": {field: visible}}
            )

    async def _token_usage(self, snapshot: dict[str, Any]) -> None:
        """Track turn usage against the baseline and stream context occupancy."""
        total = token_usage(snapshot.get("total"))
        if total is not None:
            self.usage_total = snapshot["total"]
            baseline = self.usage_baseline
            self.usage = Usage(
                prompt_tokens=max(0, total.prompt_tokens - baseline.prompt_tokens),
                completion_tokens=max(
                    0, total.completion_tokens - baseline.completion_tokens
                ),
                total_tokens=max(0, total.total_tokens - baseline.total_tokens),
            )
        # The last request measures context occupancy; cumulative totals
        # include every tool-loop request and are only for turn accounting.
        last = token_usage(snapshot.get("last"))
        if last is not None:
            context = {
                "prompt_tokens": last.prompt_tokens,
                "completion_tokens": last.completion_tokens,
                "total_tokens": last.total_tokens,
            }
            limit = snapshot.get("modelContextWindow")
            if type(limit) is int and limit > 0:
                context["context_length"] = limit
            self.context_usage = context
            await self.send(
                {"type": "part_updated", "step": 1, "delta": {"context": context}}
            )

    async def plan(self, params: dict[str, Any]) -> None:
        """Project the native plan as the session's todo list."""
        plan = params.get("plan")
        if not isinstance(plan, list):
            # Only a plan without steps clears the list.
            return
        await self.send(
            {
                "type": "todo_updated",
                "step": 1,
                "native": True,
                "todos": [
                    {
                        "content": step.get("step"),
                        "status": _PLAN_STATUSES.get(
                            str(step.get("status")), "pending"
                        ),
                    }
                    if isinstance(step, dict)
                    else {}
                    for step in plan
                ],
            }
        )

    async def item(self, item: dict[str, Any], *, completed: bool) -> None:
        """Emit balanced tool lifecycles and authoritative final text snapshots."""
        key, kind = item.get("id"), item.get("type")
        if len(self.items) + len(self.projector.calls) > MAX_TURN_ITEMS:
            raise ValueError("Codex item count limit reached")
        if not key or kind == "userMessage":
            return
        if kind in {"agentMessage", "reasoning"} and completed:
            if kind == "agentMessage":
                text = str(item.get("text") or "")
            else:
                text = "\n".join(str(x) for x in item.get("summary", []))
            if len(text.encode()) > MAX_ITEM_TEXT_BYTES:
                raise ValueError("Codex completed item exceeds limit")
            previous = self.items.get(key, {}).get("text", "")
            self.items[key] = {"type": kind, "text": text}
            accumulated = self.streamed.get(key, "")
            redactor = self.redactors.pop(key, None)
            suffix = text[len(accumulated) :] if text.startswith(accumulated) else ""
            visible = redactor.push(suffix, final=True) if redactor else text
            citation = item.get("memoryCitation")
            if kind == "agentMessage" and isinstance(citation, dict):
                await self.projector.item(
                    {"type": "memory", "id": f"{key}:memory", **citation},
                    completed=True,
                )
            # Persisted final snapshots, not the deltas, form RunResult.
            # A non-prefix revision is never appended as duplicate text.
            if visible and not previous:
                await self.send(
                    {
                        "type": "part_updated",
                        "step": 1,
                        "delta": {
                            "text" if kind == "agentMessage" else "reasoning": visible
                        },
                    }
                )
            return
        if kind == "contextCompaction":
            if completed:
                await self.send({"type": "compaction", "auto": True})
            return
        await self.projector.item(item, completed=completed)
