"""Tests for parsing ChatGPT Codex Responses SSE events into harness deltas."""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.harness.providers.base import (
    Delta,
    ProviderAuthError,
    ProviderResponseError,
    Usage,
)
from apps.harness.providers.chatgpt_events import (
    USAGE_NOT_INCLUDED_MESSAGE,
    ResponsesEventParser,
)


def _parse(parser: ResponsesEventParser, event: dict[str, Any]) -> Delta | None:
    return parser.parse(json.dumps(event))


def _call(item_id: str, arguments: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": item_id,
        "call_id": fields.pop("call_id", f"call-{item_id}"),
        "name": fields.pop("name", "read"),
        "arguments": arguments,
        **fields,
    }


def test_text_and_reasoning_deltas() -> None:
    parser = ResponsesEventParser("chatgpt")
    assert _parse(parser, {"type": "response.output_text.delta", "delta": "hi"}) == (
        Delta(text="hi")
    )
    assert _parse(parser, {"type": "response.output_text.delta", "delta": ""}) is None
    assert _parse(
        parser, {"type": "response.reasoning_text.delta", "delta": "think"}
    ) == Delta(reasoning="think")
    assert _parse(parser, {"type": "response.reasoning_text.delta", "delta": 3}) is None
    assert _parse(parser, {"type": "response.created"}) is None


def test_reasoning_summary_parts_are_separated_once() -> None:
    parser = ResponsesEventParser("chatgpt")
    first = {"type": "response.reasoning_summary_text.delta", "summary_index": 0}
    assert _parse(parser, {**first, "delta": "Plan"}) == Delta(reasoning="Plan")
    assert _parse(parser, {**first, "delta": "ning"}) == Delta(reasoning="ning")
    assert _parse(
        parser, {"type": "response.reasoning_summary_part.added", "summary_index": 1}
    ) == Delta(reasoning="\n\n")
    second = {"type": "response.reasoning_summary_text.delta", "summary_index": 1}
    assert _parse(parser, {**second, "delta": "Next"}) == Delta(reasoning="Next")
    assert _parse(parser, {**second, "delta": ""}) is None


@pytest.mark.parametrize(("index", "prefix"), [(0, ""), (2, "\n\n")])
def test_first_summary_part_breaks_only_after_skipped_parts(
    index: int, prefix: str
) -> None:
    parser = ResponsesEventParser("chatgpt")
    event = {
        "type": "response.reasoning_summary_text.delta",
        "summary_index": index,
        "delta": "x",
    }
    assert _parse(parser, event) == Delta(reasoning=f"{prefix}x")


@pytest.mark.parametrize("index", [None, "1", True])
def test_summary_parts_without_an_integer_index_never_break(index: object) -> None:
    parser = ResponsesEventParser("chatgpt")
    event = {"type": "response.reasoning_summary_part.added", "summary_index": index}
    assert _parse(parser, event) is None
    assert "reasoning_summary_index" not in parser.state


def test_function_call_arguments_stream_once_per_item() -> None:
    parser = ResponsesEventParser("chatgpt")
    added = _parse(parser, {"type": "response.output_item.added", "item": _call("i1")})
    assert added == Delta(
        tool_calls=({"index": "i1", "id": "call-i1", "name": "read", "arguments": ""},)
    )
    delta = {"type": "response.function_call_arguments.delta", "item_id": "i1"}
    assert _parse(parser, {**delta, "delta": '{"pa'}) == Delta(
        tool_calls=({"index": "i1", "arguments": '{"pa'},)
    )
    assert _parse(parser, {**delta, "delta": ""}) is None
    done = _parse(
        parser,
        {"type": "response.output_item.done", "item": _call("i1", '{"path": "a"}')},
    )
    assert done is not None
    assert done.tool_calls[0]["arguments"] == 'th": "a"}'
    finished = _parse(parser, {"type": "response.completed"})
    assert finished == Delta(finish_reason="tool_calls")


def test_done_without_streamed_arguments_sends_them_all() -> None:
    parser = ResponsesEventParser("chatgpt")
    done = _parse(
        parser,
        {
            "type": "response.output_item.done",
            "item": _call("i2", '{"a": 1}', call_id="", name=None),
        },
    )
    assert done == Delta(
        tool_calls=({"index": "i2", "id": "i2", "name": "", "arguments": '{"a": 1}'},)
    )


def test_arguments_in_the_added_item_are_not_sent_twice() -> None:
    parser = ResponsesEventParser("chatgpt")
    _parse(parser, {"type": "response.output_item.added", "item": _call("i3", "{}")})
    done = _parse(
        parser, {"type": "response.output_item.done", "item": _call("i3", "{}")}
    )
    assert done is not None
    assert done.tool_calls[0]["arguments"] == ""


def test_parallel_calls_keep_separate_argument_counts() -> None:
    parser = ResponsesEventParser("chatgpt")
    for key, fragment in (("a", "{"), ("b", '{"x":'), ("a", "}")):
        _parse(
            parser,
            {
                "type": "response.function_call_arguments.delta",
                "item_id": key,
                "delta": fragment,
            },
        )
    assert parser.state["args_sent"] == {"a": 2, "b": 5}


def test_other_output_items_are_ignored() -> None:
    parser = ResponsesEventParser("chatgpt")
    message = {"type": "response.output_item.added", "item": {"type": "message"}}
    assert _parse(parser, message) is None
    assert _parse(parser, {"type": "response.output_item.done", "item": "x"}) is None
    assert _parse(parser, {"type": "response.completed"}) == Delta(finish_reason="stop")


@pytest.mark.parametrize(
    "event",
    [
        {"type": "response.output_item.added", "item": _call("")},
        {"type": "response.function_call_arguments.delta", "delta": "x"},
    ],
)
def test_function_call_events_need_an_item_id(event: dict[str, Any]) -> None:
    with pytest.raises(ProviderResponseError, match="without an item id"):
        _parse(ResponsesEventParser("chatgpt"), event)


def test_malformed_payloads_are_refused() -> None:
    parser = ResponsesEventParser("chatgpt")
    with pytest.raises(ProviderResponseError, match="Malformed SSE payload: nope"):
        parser.parse("nope")
    with pytest.raises(ProviderResponseError, match="payload type: list") as error:
        parser.parse("[]")
    assert error.value.provider == "chatgpt"


@pytest.mark.parametrize(
    ("event", "message"),
    [
        (
            {"type": "error", "code": "server_error", "message": "boom"},
            "server_error: boom",
        ),
        ({"type": "error", "error": {"message": "only text"}}, "only text"),
        (
            {
                "type": "response.failed",
                "response": {"error": {"code": "rate", "message": "slow down"}},
            },
            "rate: slow down",
        ),
        ({"type": "error"}, "ChatGPT stream failed"),
    ],
)
def test_error_events_raise_response_errors(
    event: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProviderResponseError, match=message):
        _parse(ResponsesEventParser("chatgpt"), event)


def test_context_overflow_is_not_retryable() -> None:
    event = {"type": "error", "code": "context_length_exceeded", "message": "too long"}
    with pytest.raises(ProviderResponseError) as error:
        _parse(ResponsesEventParser("chatgpt"), event)
    assert error.value.is_retryable is False


def test_plan_without_codex_usage_is_an_auth_error() -> None:
    event = {"type": "response.failed", "error": {"code": "usage_not_included"}}
    with pytest.raises(ProviderAuthError) as error:
        _parse(ResponsesEventParser("chatgpt"), event)
    assert str(error.value) == USAGE_NOT_INCLUDED_MESSAGE
    assert error.value.is_retryable is False


def test_failed_completion_raises() -> None:
    event = {
        "type": "response.done",
        "response": {"status": "failed", "error": {"code": "x", "message": "y"}},
    }
    with pytest.raises(ProviderResponseError, match="x: y"):
        _parse(ResponsesEventParser("chatgpt"), event)


@pytest.mark.parametrize(
    ("details", "has_tools", "reason"),
    [
        (None, False, "stop"),
        (None, True, "tool_calls"),
        ({"reason": "max_output_tokens"}, True, "length"),
        ({"reason": "content_filter"}, False, "content_filter"),
        ({"reason": "other"}, False, "unknown"),
        ({"reason": "other"}, True, "tool_calls"),
        ("not a mapping", False, "stop"),
    ],
)
def test_completion_finish_reasons(
    details: object, has_tools: bool, reason: str
) -> None:
    parser = ResponsesEventParser("chatgpt")
    if has_tools:
        _parse(parser, {"type": "response.output_item.added", "item": _call("i")})
    event = {
        "type": "response.incomplete",
        "response": {"status": "incomplete", "incomplete_details": details},
    }
    delta = _parse(parser, event)
    assert delta is not None
    assert delta.finish_reason == reason
    assert delta.usage is None


def test_completion_usage_honors_the_reported_total() -> None:
    parser = ResponsesEventParser("chatgpt")
    usage = {"input_tokens": 10, "output_tokens": 4, "total_tokens": 20}
    delta = _parse(parser, {"type": "response.completed", "response": {"usage": usage}})
    assert delta == Delta(usage=Usage(10, 4, 20), finish_reason="stop")
    inclusive = {"input_tokens": 10, "output_tokens": None}
    summed = _parse(parser, {"type": "response.done", "response": {"usage": inclusive}})
    assert summed is not None
    assert summed.usage == Usage(10, 0, 10)


def test_a_reported_zero_total_is_kept() -> None:
    usage = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 0}
    delta = _parse(
        ResponsesEventParser("chatgpt"),
        {"type": "response.completed", "response": {"usage": usage}},
    )
    assert delta is not None
    assert delta.usage == Usage(3, 2, 0)


def test_argument_fragments_alone_mark_a_tool_turn() -> None:
    parser = ResponsesEventParser("chatgpt")
    _parse(
        parser,
        {
            "type": "response.function_call_arguments.delta",
            "item_id": "i",
            "delta": "{",
        },
    )
    assert _parse(parser, {"type": "response.completed", "response": {}}) == Delta(
        finish_reason="tool_calls"
    )
