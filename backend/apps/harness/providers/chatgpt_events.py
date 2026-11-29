"""Parse ChatGPT Codex Responses API SSE events into harness deltas."""

from __future__ import annotations

import json
from typing import Any

from . import _transport
from .base import (
    Delta,
    ProviderAuthError,
    ProviderResponseError,
    Usage,
)
from .context_errors import is_context_overflow_error

USAGE_NOT_INCLUDED_MESSAGE = (
    "To use Codex with your ChatGPT plan, upgrade to Plus: "
    "https://chatgpt.com/explore/plus."
)


class ResponsesEventParser:
    """Parse one Responses SSE stream; holds that stream's scratch state."""

    def __init__(self, provider: str) -> None:
        self.name = provider
        self.state: dict[str, Any] = {}

    @staticmethod
    def _stream_key(
        raw_id: Any, state: dict[str, Any], *, reuse_last: bool = False
    ) -> str:
        """Return the provider-local stream key for a function-call item.

        Non-empty string ids are used verbatim (parallel calls keep
        distinct keys); missing ids fall back to a deterministic
        per-stream counter so fragments still group stably. With
        ``reuse_last``, a missing id reuses the most recent key (used for
        ``done``/``delta`` continuations of an ``added`` slot that had no
        id); ``added`` always mints a fresh key so parallel id-less items
        never share one slot.
        """
        if isinstance(raw_id, str) and raw_id:
            state["last_key"] = raw_id
            return raw_id
        if reuse_last and isinstance(state.get("last_key"), str):
            return str(state["last_key"])
        counter = int(state.get("fallback_counter", 0) or 0)
        state["fallback_counter"] = counter + 1
        state["last_key"] = str(counter)
        return str(counter)

    @staticmethod
    def _summary_boundary_prefix(summary_index: Any, state: dict[str, Any]) -> str:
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
        """Parse one SSE data payload into a :class:`Delta`.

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
        ``reasoning_summary_part`` boundaries insert ``\\n\\n`` once
        (OpenCode splits these into separate blocks; we keep one
        reasoning string).
        """
        stream_state = self.state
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
        if event_type == "error" or event_type == "response.failed":
            self._raise_stream_error(event)
        if event_type == "response.output_text.delta":
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                return Delta(text=delta)
            return None
        if event_type == "response.reasoning_summary_part.added":
            prefix = self._summary_boundary_prefix(
                event.get("summary_index"),
                stream_state,
            )
            if prefix:
                return Delta(reasoning=prefix)
            return None
        if event_type in (
            "response.reasoning_summary_text.delta",
            "response.reasoning_text.delta",
        ):
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                prefix = ""
                if event_type == "response.reasoning_summary_text.delta":
                    prefix = self._summary_boundary_prefix(
                        event.get("summary_index"),
                        stream_state,
                    )
                return Delta(reasoning=f"{prefix}{delta}")
            return None
        if event_type == "response.output_item.added":
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") != "function_call":
                return None
            state = stream_state
            state["has_tool_calls"] = True
            key = self._stream_key(item.get("id"), state)
            call_id = str(item.get("call_id", "") or "") or key
            name = str(item.get("name", "") or "")
            arguments = str(item.get("arguments", "") or "")
            if arguments:
                args_sent = state.setdefault("args_sent", {})
                args_sent[key] = int(args_sent.get(key, 0) or 0) + len(arguments)
            return Delta(
                tool_calls=(
                    {
                        "index": key,
                        "id": call_id,
                        "name": name,
                        "arguments": arguments,
                    },
                )
            )
        if event_type == "response.function_call_arguments.delta":
            item_id = event.get("item_id")
            fragment = event.get("delta")
            if not isinstance(fragment, str) or not fragment:
                return None
            state = stream_state
            state["has_tool_calls"] = True
            key = self._stream_key(
                item_id if isinstance(item_id, str) and item_id else None,
                state,
                reuse_last=True,
            )
            args_sent = state.setdefault("args_sent", {})
            args_sent[key] = int(args_sent.get(key, 0) or 0) + len(fragment)
            return Delta(tool_calls=({"index": key, "arguments": fragment},))
        if event_type == "response.output_item.done":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                state = stream_state
                state["has_tool_calls"] = True
                key = self._stream_key(item.get("id"), state, reuse_last=True)
                call_id = str(item.get("call_id", "") or "") or key
                name = str(item.get("name", "") or "")
                full_arguments = str(item.get("arguments", "") or "")
                # finishWithInput semantics: ``done`` carries the
                # authoritative full arguments, but the runner concatenates
                # every fragment per key — so only the suffix not already
                # streamed via added/delta events is emitted (usually ""
                # when deltas were complete, or the full string when no
                # deltas arrived). Python slicing yields "" when the
                # recorded prefix is longer than the final string.
                args_sent = state.setdefault("args_sent", {})
                sent = int(args_sent.get(key, 0) or 0)
                rest = full_arguments[sent:] if sent else full_arguments
                if rest:
                    args_sent[key] = sent + len(rest)
                return Delta(
                    tool_calls=(
                        {
                            "index": key,
                            "id": call_id,
                            "name": name,
                            "arguments": rest,
                        },
                    )
                )
            return None
        if event_type in ("response.completed", "response.incomplete", "response.done"):
            response = event.get("response")
            if not isinstance(response, dict):
                has_tools = bool(stream_state.get("has_tool_calls"))
                return Delta(finish_reason="tool_calls" if has_tools else "stop")
            if response.get("status") == "failed":
                self._raise_stream_error(response)
            usage = self._usage_from_response(response)
            has_tools = bool(stream_state.get("has_tool_calls"))
            return Delta(
                usage=usage,
                finish_reason=self._map_finish_reason(response, has_tools),
            )
        return None

    @staticmethod
    def _map_finish_reason(response: dict[str, Any], has_tool_calls: bool) -> str:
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

    def _raise_stream_error(self, event: dict[str, Any]) -> None:
        """Raise a provider error for failed stream events.

        Mirrors OpenCode ``openai-responses.ts`` ``providerError``: when both
        code and message are present the message is prefixed as
        ``"code: message"``; ``context_length_exceeded`` (or any overflow
        text per :func:`is_context_overflow_error`) is raised as
        a non-retryable :class:`ProviderResponseError` whose message and
        ``response_body`` both carry the overflow text so downstream
        compaction detection finds it.
        """
        error = event.get("error")
        if not isinstance(error, dict):
            error = event
        nested = event.get("response")
        nested_error = nested.get("error") if isinstance(nested, dict) else None
        code = str(error.get("code", "") or "")
        message = str(error.get("message", "") or "")
        if not code and isinstance(nested_error, dict):
            code = str(nested_error.get("code", "") or "")
        if not message and isinstance(nested_error, dict):
            message = str(nested_error.get("message", "") or "")
        if code == "usage_not_included":
            raise ProviderAuthError(
                USAGE_NOT_INCLUDED_MESSAGE,
                provider=self.name,
                is_retryable=False,
            )
        if code and message:
            text = f"{code}: {message}"
        else:
            text = message or code or "ChatGPT stream failed"
        if code == "context_length_exceeded" or is_context_overflow_error(
            RuntimeError(text)
        ):
            raise ProviderResponseError(
                text,
                provider=self.name,
                response_body=text[: _transport.RESPONSE_BODY_MAX_CHARS],
                is_retryable=False,
            )
        raise ProviderResponseError(
            text,
            provider=self.name,
            response_body=text[: _transport.RESPONSE_BODY_MAX_CHARS],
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
