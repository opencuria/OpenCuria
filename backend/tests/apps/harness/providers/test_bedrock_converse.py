"""Tests for the Bedrock Converse request body and message conversion."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from apps.harness.providers.base import (
    ChatOptions,
    LLMMessage,
    ProviderResponseError,
    ToolSchema,
)
from apps.harness.providers.bedrock_converse import (
    DEFAULT_MAX_TOKENS,
    build_converse_body,
    convert_messages,
    resolve_bedrock_model_id,
)
from tests.apps.harness.support.fakes import tool_exchange


def _body(*args: Any) -> dict[str, Any]:
    return build_converse_body(*args, region="us-east-1")


def test_resolve_bedrock_model_id_passthrough() -> None:
    """ARNs and prefixed ids are left unchanged."""
    arn = "arn:aws:bedrock:us-east-1:123:model/foo"
    assert resolve_bedrock_model_id(arn, "us-east-1") == arn
    assert resolve_bedrock_model_id("us.foo", "us-west-2") == "us.foo"
    assert resolve_bedrock_model_id("global.foo", "us-east-1") == "global.foo"


def test_resolve_bedrock_model_id_us_prefix() -> None:
    """US commercial regions prefix eligible Claude/Nova models."""
    model = "anthropic.claude-3-5-sonnet-20241022-v2:0"
    assert resolve_bedrock_model_id(model, "us-east-1") == f"us.{model}"
    assert resolve_bedrock_model_id(model, "us-gov-west-1") == model


def test_build_converse_body_messages_tools_and_system() -> None:
    """Request body maps system, messages, tools, and inference config."""
    messages = [
        LLMMessage(role="system", content="You are helpful."),
        LLMMessage(role="user", content="Hello"),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "tool-1",
                    "name": "read",
                    "arguments": '{"path":"a.txt"}',
                }
            ],
        ),
        LLMMessage(role="tool", content="file body", tool_call_id="tool-1"),
        LLMMessage(role="user", content="Thanks"),
    ]
    tools = [
        ToolSchema(
            name="read",
            description="Read a file",
            parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        )
    ]
    body = _body(
        "anthropic.claude-3-5-sonnet-20241022-v2:0",
        messages,
        tools,
        ChatOptions(temperature=0.5, max_tokens=1024),
    )

    assert body["modelId"].startswith("us.")
    assert body["system"] == [{"text": "You are helpful."}]
    assert body["inferenceConfig"]["maxTokens"] == 1024
    assert body["inferenceConfig"]["temperature"] == 0.5
    assert body["toolConfig"]["toolChoice"] == {"auto": {}}
    assert body["toolConfig"]["tools"][0]["toolSpec"]["name"] == "read"

    converse = body["messages"]
    assert converse[0] == {"role": "user", "content": [{"text": "Hello"}]}
    assert converse[1]["role"] == "assistant"
    assert converse[1]["content"][0]["toolUse"]["toolUseId"] == "tool-1"
    assert converse[2]["role"] == "user"
    assert converse[2]["content"][0]["toolResult"]["toolUseId"] == "tool-1"
    merged = converse[2]["content"]
    assert merged[-1] == {"text": "Thanks"}


def test_build_converse_body_assistant_text_before_tool_use() -> None:
    """Assistant text replays before toolUse (observed provider order)."""
    _, messages = convert_messages(
        [
            LLMMessage(
                role="assistant",
                content="working on it",
                tool_calls=[
                    {
                        "id": "tool-1",
                        "name": "read",
                        "arguments": '{"path":"a.txt"}',
                    }
                ],
            )
        ],
    )
    assert messages[0]["role"] == "assistant"
    content = messages[0]["content"]
    kinds = ["text" if "text" in block else "toolUse" for block in content]
    assert kinds == ["text", "toolUse"]
    assert content[0] == {"text": "working on it"}
    assert content[1]["toolUse"]["toolUseId"] == "tool-1"


def test_build_converse_body_thinking_budget_mapping() -> None:
    """Claude thinking uses effort budgets and bumps maxTokens above budget."""
    body = _body(
        "anthropic.claude-3-5-sonnet-20241022-v2:0",
        [LLMMessage(role="user", content="think")],
        [],
        ChatOptions(reasoning_effort="high", max_tokens=1000),
    )
    thinking = body["additionalModelRequestFields"]["thinking"]
    assert thinking == {"type": "enabled", "budget_tokens": 16384}
    assert body["inferenceConfig"]["maxTokens"] == 16385
    assert "temperature" not in body["inferenceConfig"]


def test_tool_choice_mapping_variants() -> None:
    """auto/required/tool-name map; none omits toolConfig entirely."""
    user = [LLMMessage(role="user", content="hi")]
    tools = [ToolSchema(name="read", description="r", parameters={"type": "object"})]
    assert _body("nova-micro", user, tools, ChatOptions())["toolConfig"][
        "toolChoice"
    ] == {"auto": {}}
    assert _body("nova-micro", user, tools, ChatOptions(tool_choice="required"))[
        "toolConfig"
    ]["toolChoice"] == {"any": {}}
    assert _body("nova-micro", user, tools, ChatOptions(tool_choice="read"))[
        "toolConfig"
    ]["toolChoice"] == {"tool": {"name": "read"}}
    assert "toolConfig" not in _body(
        "nova-micro", user, tools, ChatOptions(tool_choice="none")
    )


def test_tool_result_error_status_heuristic() -> None:
    """Runner failure text maps to status error; success stays success."""
    _, messages = convert_messages(
        [
            LLMMessage(
                role="tool",
                content="Tool 'read' failed: boom",
                tool_call_id="t1",
            ),
            LLMMessage(role="tool", content="file body", tool_call_id="t2"),
        ],
    )
    results = [
        block["toolResult"]
        for msg in messages
        for block in msg["content"]
        if "toolResult" in block
    ]
    assert results[0]["status"] == "error"
    assert results[1]["status"] == "success"


def test_user_image_part_becomes_bedrock_image_block() -> None:
    """image_url data-URL parts lower to typed Bedrock image blocks."""
    import base64

    raw = base64.b64encode(b"\x89PNGdata").decode()
    _, messages = convert_messages(
        [
            LLMMessage(
                role="user",
                content=[
                    {"type": "text", "text": "see"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{raw}"},
                    },
                    {"type": "text", "text": ""},
                ],
            )
        ],
    )
    blocks = messages[0]["content"]
    assert {"text": "see"} in blocks
    images = [b["image"] for b in blocks if "image" in b]
    assert images
    assert images[0]["format"] == "png"
    assert images[0]["source"]["bytes"] == b"\x89PNGdata"
    assert not [b for b in blocks if b == {"text": ""}]


def test_user_unknown_image_mime_raises() -> None:
    """Unknown image MIMEs raise instead of being silently dropped."""
    import base64

    raw = base64.b64encode(b"svg").decode()
    with pytest.raises(ProviderResponseError, match="does not support image"):
        convert_messages(
            [
                LLMMessage(
                    role="user",
                    content=[
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/svg+xml;base64,{raw}"},
                        }
                    ],
                )
            ],
        )


def test_tool_image_part_becomes_bedrock_image_block() -> None:
    """Tool image_url parts lower to typed Bedrock image blocks."""
    import base64

    raw = base64.b64encode(b"\x89PNGdata").decode()
    _, messages = convert_messages(
        [
            *tool_exchange(
                [
                    {"type": "text", "text": "Image read successfully"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{raw}"},
                    },
                ],
                call_id="t1",
                tool="read",
                arguments='{"path":"cat.png"}',
            ),
        ],
    )
    results = [
        block["toolResult"]
        for msg in messages
        for block in msg["content"]
        if "toolResult" in block
    ]
    assert results
    assert results[0]["toolUseId"] == "t1"
    assert results[0]["status"] == "success"
    assert {"text": "Image read successfully"} in results[0]["content"]
    images = [b["image"] for b in results[0]["content"] if "image" in b]
    assert images
    assert images[0]["format"] == "png"
    assert images[0]["source"]["bytes"] == b"\x89PNGdata"


def test_tool_pdf_file_part_is_skipped_without_crash() -> None:
    """PDF file parts in tool results are skipped (text survives).

    Converse ``toolResult`` blocks cannot carry ``document`` blocks, so
    PDFs are dropped there (documents still ride on user messages).
    """
    import base64

    raw = base64.b64encode(b"%PDF-data").decode()
    _, messages = convert_messages(
        [
            *tool_exchange(
                [
                    {"type": "text", "text": "PDF read successfully"},
                    {
                        "type": "file",
                        "mime": "application/pdf",
                        "url": f"data:application/pdf;base64,{raw}",
                        "filename": "doc.pdf",
                    },
                ],
                call_id="t1",
                tool="read",
                arguments='{"path":"doc.pdf"}',
            ),
        ],
    )
    results = [
        block["toolResult"]
        for msg in messages
        for block in msg["content"]
        if "toolResult" in block
    ]
    assert results
    assert results[0]["toolUseId"] == "t1"
    assert results[0]["status"] == "success"
    assert {"text": "PDF read successfully"} in results[0]["content"]
    assert not [b for b in results[0]["content"] if "document" in b]
    assert not [b for b in results[0]["content"] if "image" in b]


@pytest.mark.parametrize(
    ("model", "region", "expected"),
    [
        ("anthropic.claude-3", "eu-central-1", "eu.anthropic.claude-3"),
        ("meta.llama3-70b", "eu-west-1", "eu.meta.llama3-70b"),
        ("meta.llama3-70b", "us-east-1", "meta.llama3-70b"),
        ("anthropic.claude-3", "eu-unknown-9", "anthropic.claude-3"),
        ("amazon.nova-pro-v1", "ap-northeast-1", "jp.amazon.nova-pro-v1"),
        ("amazon.nova-pro-v1", "ap-south-1", "apac.amazon.nova-pro-v1"),
        (
            "anthropic.claude-sonnet-4-5-v1",
            "ap-southeast-2",
            "au.anthropic.claude-sonnet-4-5-v1",
        ),
        (
            "anthropic.claude-3-5-sonnet",
            "ap-southeast-2",
            "anthropic.claude-3-5-sonnet",
        ),
        ("deepseek.r1-v1", "us-west-2", "us.deepseek.r1-v1"),
        ("deepseek.v3.2-v1", "us-west-2", "deepseek.v3.2-v1"),
        ("vendor.DeepSeek-V3.2", "us-west-2", "vendor.DeepSeek-V3.2"),
        ("anthropic.claude-3", "ca-central-1", "anthropic.claude-3"),
        ("anthropic.claude-3", "", "us.anthropic.claude-3"),
        ("eu.anthropic.claude-3", "us-east-1", "eu.anthropic.claude-3"),
    ],
)
def test_cross_region_profiles_per_region_group(
    model: str, region: str, expected: str
) -> None:
    assert resolve_bedrock_model_id(model, region) == expected


def test_body_without_system_tools_or_options_uses_defaults() -> None:
    body = _body(
        "amazon.titan", [LLMMessage(role="user", content="hi")], [], ChatOptions()
    )
    assert body == {
        "modelId": "amazon.titan",
        "messages": [{"role": "user", "content": [{"text": "hi"}]}],
        "inferenceConfig": {"maxTokens": DEFAULT_MAX_TOKENS},
    }


def test_thinking_only_for_claude_with_unknown_effort_as_medium() -> None:
    user = [LLMMessage(role="user", content="think")]
    claude = _body(
        "anthropic.claude-3",
        user,
        [],
        ChatOptions(reasoning_effort=" Turbo ", max_tokens=99_999),
    )
    assert claude["additionalModelRequestFields"] == {
        "thinking": {"type": "enabled", "budget_tokens": 4096}
    }
    assert claude["inferenceConfig"] == {"maxTokens": 99_999}
    other = _body(
        "amazon.nova-pro",
        user,
        [],
        ChatOptions(reasoning_effort="high", temperature=0.2),
    )
    assert "additionalModelRequestFields" not in other
    assert other["inferenceConfig"]["temperature"] == 0.2


def test_tools_need_a_choice_and_project_their_schema() -> None:
    user = [LLMMessage(role="user", content="hi")]
    tool = ToolSchema(name="read", description="r", parameters={"properties": {}})
    body = _body("amazon.nova-pro", user, [tool], ChatOptions(tool_choice="auto"))
    assert body["toolConfig"]["tools"] == [
        {
            "toolSpec": {
                "name": "read",
                "description": "r",
                "inputSchema": {"json": {"properties": {}, "type": "object"}},
            }
        }
    ]
    assert body["toolConfig"]["toolChoice"] == {"auto": {}}
    assert "toolConfig" not in _body("amazon.nova-pro", user, [], ChatOptions())


def test_system_prompts_are_joined_and_empty_turns_dropped() -> None:
    system, messages = convert_messages(
        [
            LLMMessage(role="system", content="one"),
            LLMMessage(role="system", content=""),
            LLMMessage(role="system", content=[{"type": "text", "text": "two"}]),
            LLMMessage(role="user", content=""),
            LLMMessage(role="developer", content="ignored"),
            LLMMessage(role="user", content="a"),
            LLMMessage(role="user", content=[{"type": "input_text", "text": "b"}]),
        ]
    )
    assert system == [{"text": "one\ntwo"}]
    assert messages == [{"role": "user", "content": [{"text": "a"}, {"text": "b"}]}]


def test_assistant_replays_reasoning_then_text_then_tool_use() -> None:
    _, messages = convert_messages(
        [
            LLMMessage(
                role="assistant",
                content=[
                    {"type": "reasoning", "text": "hmm"},
                    {"type": "reasoning_text", "text": ""},
                    {"type": "text", "text": "ok"},
                ],
                tool_calls=[
                    {"id": "a", "function": {"name": "read", "arguments": '{"p": 1}'}},
                    {"id": "b", "name": "list", "arguments": {"dir": "/"}},
                    {"id": "c", "name": "bad", "arguments": "not json"},
                    {"id": None, "name": "arr", "arguments": "[1]"},
                    {"function": "broken"},
                ],
            )
        ]
    )
    content = messages[0]["content"]
    assert content[0] == {"reasoningContent": {"reasoningText": {"text": "hmm"}}}
    assert content[1] == {"text": "ok"}
    uses = [block["toolUse"] for block in content[2:]]
    assert uses == [
        {"toolUseId": "a", "name": "read", "input": {"p": 1}},
        {"toolUseId": "b", "name": "list", "input": {"dir": "/"}},
        {"toolUseId": "c", "name": "bad", "input": {}},
        {"toolUseId": "", "name": "arr", "input": {}},
        {"toolUseId": "", "name": "", "input": {}},
    ]


def test_tool_results_without_usable_parts_keep_their_text() -> None:
    _, messages = convert_messages(
        [
            LLMMessage(role="tool", content="", tool_call_id=None),
            LLMMessage(
                role="tool",
                content=[{"type": "file", "url": "data:application/pdf;base64,AA"}],
                tool_call_id="t2",
            ),
        ]
    )
    first, second = (block["toolResult"] for block in messages[0]["content"])
    assert first == {"toolUseId": "", "content": [{"text": ""}], "status": "success"}
    assert second["content"] == [{"text": ""}]


def test_tool_results_drop_document_media_but_keep_images() -> None:
    pdf = "data:application/pdf;base64," + base64.b64encode(b"%PDF").decode()
    png = "data:image/png;base64," + base64.b64encode(b"png").decode()
    _, messages = convert_messages(
        [
            LLMMessage(
                role="tool",
                content=[
                    {"type": "document", "data": pdf},
                    {"type": "image_url", "image_url": png},
                    {"type": "output_text", "text": "done"},
                ],
                tool_call_id="t",
            )
        ]
    )
    result = messages[0]["content"][0]["toolResult"]
    assert result["content"] == [
        {"image": {"format": "png", "source": {"bytes": b"png"}}},
        {"text": "done"},
    ]


def test_user_documents_ride_on_user_messages() -> None:
    pdf = "data:application/pdf;base64," + base64.b64encode(b"%PDF").decode()
    _, messages = convert_messages(
        [
            LLMMessage(
                role="user",
                content=[{"type": "file", "url": pdf, "filename": "r.pdf"}],
            )
        ]
    )
    assert messages[0]["content"] == [
        {"document": {"format": "pdf", "name": "r.pdf", "source": {"bytes": b"%PDF"}}}
    ]


def test_media_errors_name_the_bedrock_provider() -> None:
    with pytest.raises(ProviderResponseError) as error:
        convert_messages(
            [LLMMessage(role="user", content=[{"type": "image_url", "image_url": ""}])]
        )
    assert error.value.provider == "amazon-bedrock"
