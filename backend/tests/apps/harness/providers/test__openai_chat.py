"""Tests for the OpenAI Chat Completions wire format shared by OpenAI-style APIs."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from typing_extensions import override

from apps.harness.providers._openai_chat import (
    OpenAIChatHttpAdapter,
    apply_generation_options,
    lower_message,
    lower_tool_calls,
    map_finish_reason,
    map_usage,
    tools_payload,
)
from apps.harness.providers._streaming import StreamContext
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
)


def test_map_finish_reason_normalizes_variants() -> None:
    """Finish reasons normalize incl. hyphenated content-filter."""
    assert map_finish_reason(None) is None
    assert map_finish_reason("stop") == "stop"
    assert map_finish_reason("length") == "length"
    assert map_finish_reason("content_filter") == "content_filter"
    assert map_finish_reason("content-filter") == "content_filter"
    assert map_finish_reason("function_call") == "tool_calls"
    assert map_finish_reason("tool_calls") == "tool_calls"
    assert map_finish_reason("something_new") == "unknown"


def test_map_usage_total_fallback_and_cost() -> None:
    """Reported total wins; else prompt+completion; cost preserved."""
    usage = map_usage(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 0, "cost": 0.5},
        include_cost=True,
    )
    assert usage is not None
    assert usage.total_tokens == 15
    assert usage.cost == pytest.approx(0.5)
    usage_reported = map_usage(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99}
    )
    assert usage_reported is not None
    assert usage_reported.total_tokens == 99
    assert map_usage("nope") is None


def test_map_usage_without_counts_or_cost() -> None:
    usage = map_usage({"prompt_tokens": None, "cost": 2.0})
    assert usage is not None
    assert (usage.prompt_tokens, usage.total_tokens, usage.cost) == (0, 0, 0.0)
    only_completion = map_usage({"completion_tokens": 4})
    assert only_completion is not None
    assert only_completion.total_tokens == 4


def test_tools_payload_projects_each_schema() -> None:
    tool = ToolSchema(
        name="read",
        description="Read a file",
        parameters={"anyOf": [{"properties": {"path": {"type": "string"}}}]},
    )
    assert tools_payload([tool]) == [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read a file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
        }
    ]


@pytest.mark.parametrize(
    ("tool_choice", "expected"),
    [
        ("auto", "auto"),
        ("none", "none"),
        ("required", "required"),
        ("read", {"type": "function", "function": {"name": "read"}}),
    ],
)
def test_generation_options_map_tool_choice(tool_choice: str, expected: object) -> None:
    payload: dict[str, Any] = {}
    apply_generation_options(payload, ChatOptions(tool_choice=tool_choice))
    assert payload == {"tool_choice": expected}


def test_generation_options_set_only_given_values() -> None:
    payload: dict[str, Any] = {"model": "m"}
    apply_generation_options(payload, ChatOptions())
    assert payload == {"model": "m"}
    apply_generation_options(payload, ChatOptions(temperature=0.0, max_tokens=0))
    assert payload == {"model": "m", "temperature": 0.0, "max_tokens": 0}


def test_tool_calls_replay_in_openai_shape() -> None:
    ready = {
        "id": "a",
        "type": "function",
        "function": {"name": "x", "arguments": "{}"},
    }
    calls = lower_tool_calls(
        [
            ready,
            {"id": "b", "name": "read", "arguments": {"path": "a.txt"}},
            {"name": "bare"},
        ]
    )
    assert calls[0] is ready
    assert calls[1] == {
        "id": "b",
        "type": "function",
        "function": {"name": "read", "arguments": json.dumps({"path": "a.txt"})},
    }
    assert calls[2] == {
        "id": "",
        "type": "function",
        "function": {"name": "bare", "arguments": ""},
    }


def test_assistant_tool_call_messages_keep_their_content_and_id() -> None:
    message = LLMMessage(
        role="assistant",
        content=None,
        tool_calls=[{"id": "c", "name": "read", "arguments": "{}"}],
        tool_call_id="parent",
    )
    lowered = lower_message(message)
    assert lowered["content"] is None
    assert lowered["tool_calls"][0]["function"]["name"] == "read"
    assert lowered["tool_call_id"] == "parent"


def test_other_messages_carry_only_present_fields() -> None:
    assert lower_message(LLMMessage(role="user", content="hi")) == {
        "role": "user",
        "content": "hi",
    }
    assert lower_message(LLMMessage(role="assistant")) == {"role": "assistant"}
    parts = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]
    assert lower_message(LLMMessage(role="tool", content=parts, tool_call_id="c1")) == {
        "role": "tool",
        "content": parts,
        "tool_call_id": "c1",
    }
    raw_calls = [{"id": "x"}]
    user = lower_message(LLMMessage(role="user", content="", tool_calls=raw_calls))
    assert user == {"role": "user", "content": "", "tool_calls": raw_calls}


class _EchoAdapter(OpenAIChatHttpAdapter):
    """Sends nothing: answers with the payload it would send."""

    name = "echo"
    label = "Echo"

    def __init__(self, base_url: str, failure: Exception | None = None) -> None:
        super().__init__(base_url, private_hosts=["10.0.0.5"], client=None)
        self.failure = failure
        self.contexts: list[StreamContext] = []

    @override
    def _build_payload(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, "messages": len(messages)}
        apply_generation_options(payload, opts)
        return payload

    @override
    async def _send(
        self, payload: dict[str, Any], context: StreamContext
    ) -> AsyncIterator[Delta]:
        self.contexts.append(context)
        yield Delta(text=json.dumps(payload, sort_keys=True))
        if self.failure is not None:
            raise self.failure


async def _collect(
    adapter: OpenAIChatHttpAdapter, opts: ChatOptions | None
) -> list[str]:
    return [
        delta.text
        async for delta in adapter.chat_stream(
            "m", [LLMMessage(role="user", content="hi")], [], opts
        )
    ]


async def test_chat_stream_builds_the_payload_with_default_options() -> None:
    adapter = _EchoAdapter("https://api.example/v1/")
    assert await _collect(adapter, None) == ['{"messages": 1, "model": "m"}']
    assert adapter.contexts[0].options == ChatOptions()
    assert (adapter.contexts[0].provider, adapter.contexts[0].label) == ("echo", "Echo")
    assert await _collect(adapter, ChatOptions(max_tokens=5)) == [
        '{"max_tokens": 5, "messages": 1, "model": "m"}'
    ]


async def test_chat_stream_maps_http_errors_and_keeps_provider_errors() -> None:
    timeout = _EchoAdapter("https://api.example", httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderTimeoutError):
        await _collect(timeout, None)
    failing = ProviderResponseError("bad", provider="echo")
    broken = _EchoAdapter("https://api.example", failing)
    with pytest.raises(ProviderResponseError) as error:
        await _collect(broken, None)
    assert error.value is failing


@pytest.mark.parametrize(
    "base_url", ["", "ftp://api.example", "https://127.0.0.1/v1", "https://u@x.test"]
)
def test_adapter_refuses_unsafe_base_urls(base_url: str) -> None:
    with pytest.raises(ValueError, match="base_url"):
        _EchoAdapter(base_url)


def test_adapter_allows_configured_private_hosts() -> None:
    assert (
        _EchoAdapter("http://10.0.0.5:8000/v1")._base_url == "http://10.0.0.5:8000/v1"
    )
