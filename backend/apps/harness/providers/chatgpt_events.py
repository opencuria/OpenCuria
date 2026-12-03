"""Parse ChatGPT Codex Responses API SSE events into harness deltas."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, NoReturn

from . import _transport
from .base import (
    Delta,
    ProviderAuthError,
    ProviderResponseError,
    Usage,
)

USAGE_NOT_INCLUDED_MESSAGE = (
    "To use Codex with your ChatGPT plan, upgrade to Plus: "
    "https://chatgpt.com/explore/plus."
)


class ResponsesEventParser:
    """Parse one Responses SSE stream; holds that stream's scratch state."""

    def __init__(self, provider: str) -> None:
        self.name = provider
        self.state: dict[str, Any] = {}
        self._handlers: dict[str, Callable[[dict[str, Any]], Delta | None]] = {
            "response.output_text.delta": self._text_delta,
            "response.reasoning_summary_part.added": self._summary_part,
            "response.reasoning_summary_text.delta": self._summary_text_delta,
            "response.reasoning_text.delta": self._reasoning_delta,
            "response.output_item.added": self._item_added,
            "response.function_call_arguments.delta": self._arguments_delta,
            "response.output_item.done": self._item_done,
            "response.completed": self._completed,
            "response.incomplete": self._completed,
            "response.done": self._completed,
        }

    def _item_key(self, raw_id: object) -> str:
        """Return the stream key of a function-call item (its Responses item id).

        Parallel calls keep distinct keys; the protocol always sends an id.
        """
        if isinstance(raw_id, str) and raw_id:
            return raw_id
        raise ProviderResponseError(
            "Function call event without an item id", provider=self.name
        )

    @staticmethod
    def _summary_boundary_prefix(summary_index: object, state: dict[str, Any]) -> str:
        """Return a paragraph break when a new reasoning summary part starts.

        Codex streams each ``summary_index`` as a short title with no
        trailing newline. Concatenating deltas would glue
        ``implementation`` to ``Defining``. ``summary_index > 0`` on the
        first seen part still gets a leading break (index 0 was skipped).
        Missing or non-int indexes leave existing streams unchanged.
        """
        if isinstance(summary_index, bool) or not isinstance(summary_index, int):
            return ""
        last = state.get("reasoning_summary_index")
        if last is None:
            state["reasoning_summary_index"] = summary_index
            return "\n\n" if summary_index > 0 else ""
        if summary_index == last:
            return ""
        state["reasoning_summary_index"] = summary_index
        return "\n\n"

    def parse(self, data: str) -> Delta | None:
        r"""Parse one SSE data payload into a :class:`Delta`.

                Function-call streaming follows OpenCode's Responses protocol
                (``openai-responses.ts``): ``response.output_item.added`` opens a
                slot keyed by ``item.id``, ``response.function_call_arguments.delta``
                appends fragments keyed by ``item_id``, and
                ``response.output_item.done`` finalizes with authoritative arguments.

                The parser's per-stream state tracks ``args_sent`` (``item.id`` ->
                already-emitted argument chars) so the ``done`` event only carries
                the not-yet-sent suffix — the runner concatenates fragments per
                key, and re-sending the full arguments would double them. It also
                tracks ``reasoning_summary_index`` so Codex
                ``reasoning_summary_part`` boundaries insert ``

        `` once
                (OpenCode splits these into separate blocks; we keep one
                reasoning string).
        """
        try:
            event = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"Malformed SSE payload: {data[:200]}",
                provider=self.name,
            ) from exc
        if not isinstance(event, dict):
            raise ProviderResponseError(
                f"Unexpected SSE payload type: {type(event).__name__}",
                provider=self.name,
            )
        event_type = str(event.get("type", "") or "")
        if event_type in ("error", "response.failed"):
            self._raise_stream_error(event)
        handler = self._handlers.get(event_type)
        return handler(event) if handler is not None else None

    @staticmethod
    def _text_delta(event: dict[str, Any]) -> Delta | None:
        delta = event.get("delta")
        return Delta(text=delta) if isinstance(delta, str) and delta else None

    def _summary_part(self, event: dict[str, Any]) -> Delta | None:
        prefix = self._summary_boundary_prefix(event.get("summary_index"), self.state)
        return Delta(reasoning=prefix) if prefix else None

    def _summary_text_delta(self, event: dict[str, Any]) -> Delta | None:
        delta = event.get("delta")
        if not isinstance(delta, str) or not delta:
            return None
        prefix = self._summary_boundary_prefix(event.get("summary_index"), self.state)
        return Delta(reasoning=f"{prefix}{delta}")

    @staticmethod
    def _reasoning_delta(event: dict[str, Any]) -> Delta | None:
        delta = event.get("delta")
        return Delta(reasoning=delta) if isinstance(delta, str) and delta else None

    def _item_added(self, event: dict[str, Any]) -> Delta | None:
        item = self._function_call_item(event)
        if item is None:
            return None
        key = self._item_key(item.get("id"))
        arguments = str(item.get("arguments", "") or "")
        if arguments:
            self._record_sent(key, len(arguments))
        return self._call_delta(item, key, arguments)

    def _arguments_delta(self, event: dict[str, Any]) -> Delta | None:
        item_id = event.get("item_id")
        fragment = event.get("delta")
        if not isinstance(fragment, str) or not fragment:
            return None
        self.state["has_tool_calls"] = True
        key = self._item_key(item_id)
        self._record_sent(key, len(fragment))
        return Delta(tool_calls=({"index": key, "arguments": fragment},))

    def _item_done(self, event: dict[str, Any]) -> Delta | None:
        """Finish a function call with only the not yet streamed arguments.

        finishWithInput semantics: ``done`` carries the authoritative full
        arguments, but the runner concatenates every fragment per key — so
        only the suffix not already streamed via added/delta events is
        emitted (usually "" when deltas were complete, or the full string
        when no deltas arrived). Python slicing yields "" when the recorded
        prefix is longer than the final string.
        """
        item = self._function_call_item(event)
        if item is None:
            return None
        key = self._item_key(item.get("id"))
        full_arguments = str(item.get("arguments", "") or "")
        sent = self._sent(key)
        rest = full_arguments[sent:] if sent else full_arguments
        if rest:
            self._record_sent(key, len(rest))
        return self._call_delta(item, key, rest)

    def _completed(self, event: dict[str, Any]) -> Delta:
        response = event.get("response")
        has_tools = bool(self.state.get("has_tool_calls"))
        if not isinstance(response, dict):
            return Delta(finish_reason="tool_calls" if has_tools else "stop")
        if response.get("status") == "failed":
            self._raise_stream_error(response)
        return Delta(
            usage=self._usage_from_response(response),
            finish_reason=self._map_finish_reason(response, has_tool_calls=has_tools),
        )

    def _function_call_item(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Return the event's function-call item (marking a tool turn), if any."""
        item = event.get("item")
        if not isinstance(item, dict) or item.get("type") != "function_call":
            return None
        self.state["has_tool_calls"] = True
        return item

    @staticmethod
    def _call_delta(item: dict[str, Any], key: str, arguments: str) -> Delta:
        return Delta(
            tool_calls=(
                {
                    "index": key,
                    "id": str(item.get("call_id", "") or "") or key,
                    "name": str(item.get("name", "") or ""),
                    "arguments": arguments,
                },
            )
        )

    def _sent(self, key: str) -> int:
        """Return how many argument characters of *key* were emitted."""
        return int(self.state.setdefault("args_sent", {}).get(key, 0) or 0)

    def _record_sent(self, key: str, count: int) -> None:
        self.state.setdefault("args_sent", {})[key] = self._sent(key) + count

    @staticmethod
    def _map_finish_reason(response: dict[str, Any], *, has_tool_calls: bool) -> str:
        """Map ``incomplete_details.reason`` to harness finish reasons.

        OpenCode parity (openai-responses.ts ``mapFinishReason``): the
        top-level ``response.status`` ("completed"/"incomplete"/"failed")
        is a lifecycle marker, not a finish reason. Only ``failed`` is an
        error (handled via ``response.failed``/``error`` events upstream);
        here ``completed``/``incomplete`` both finish normally with the
        reason taken from ``incomplete_details.reason``.
        """
        details = response.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if reason is None:
            return "tool_calls" if has_tool_calls else "stop"
        if reason == "max_output_tokens":
            return "length"
        if reason == "content_filter":
            return "content_filter"
        return "tool_calls" if has_tool_calls else "unknown"

    def _raise_stream_error(self, event: dict[str, Any]) -> NoReturn:
        """Raise a provider error for failed stream events.

        Mirrors OpenCode ``openai-responses.ts`` ``providerError`` (see
        :func:`~._transport.stream_failure`); a plan without Codex usage is an
        authorization error.
        """
        error = event.get("error")
        if not isinstance(error, dict):
            error = event
        nested = event.get("response")
        nested_error = nested.get("error") if isinstance(nested, dict) else None
        if not isinstance(nested_error, dict):
            nested_error = {}
        code = str(error.get("code", "") or "") or str(
            nested_error.get("code", "") or ""
        )
        message = str(error.get("message", "") or "") or str(
            nested_error.get("message", "") or ""
        )
        if code == "usage_not_included":
            raise ProviderAuthError(
                USAGE_NOT_INCLUDED_MESSAGE,
                provider=self.name,
                is_retryable=False,
            )
        raise _transport.stream_failure(
            code, message, provider=self.name, fallback="ChatGPT stream failed"
        )

    @staticmethod
    def _usage_from_response(response: dict[str, Any]) -> Usage | None:
        """Map Responses API usage into harness :class:`Usage`.

        ``input_tokens`` is the inclusive total (``cached_tokens`` is a
        subset), so cached tokens are never added on top (OpenCode
        totalTokens policy: honor the provider total, else input+output).
        """
        raw_usage = response.get("usage")
        if not isinstance(raw_usage, dict):
            return None
        prompt_tokens = int(raw_usage.get("input_tokens", 0) or 0)
        completion_tokens = int(raw_usage.get("output_tokens", 0) or 0)
        reported_total = raw_usage.get("total_tokens")
        total_tokens = (
            int(reported_total)
            if reported_total is not None
            else prompt_tokens + completion_tokens
        )
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )
