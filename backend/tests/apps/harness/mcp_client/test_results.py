"""Tests for normalizing MCP call results into harness tool results."""

from __future__ import annotations

import base64
import json

import mcp.types as types
import pytest
from pydantic import AnyUrl

from apps.harness.mcp_client import results
from apps.harness.mcp_client.results import MAX_MCP_IMAGE_BYTES, normalize_call_result
from apps.harness.tools.base import ToolError

_COMPUTER_USE_META = {"codex/nodeReplExecutionDurationMs": 12}


def _text_result(*texts: str, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=t) for t in texts],
        isError=is_error,
    )


def test_normalize_text_and_structured():
    result = _text_result("hello", "world")
    normalized = normalize_call_result(result)
    assert normalized.output == "hello\nworld"
    structured = types.CallToolResult(
        content=[],
        structuredContent={"answer": 42},
    )
    assert json.loads(normalize_call_result(structured).output) == {"answer": 42}
    serialized = types.CallToolResult(
        content=[types.TextContent(type="text", text='{"b": 1,"a": [2]}')],
        structuredContent={"a": [2], "b": 1},
    )
    assert normalize_call_result(serialized).output == '{"b": 1,"a": [2]}'
    supplemented = types.CallToolResult(
        content=[types.TextContent(type="text", text="summary")],
        structuredContent={"answer": 42},
    )
    assert normalize_call_result(supplemented).output == 'summary\n{"answer": 42}'
    with pytest.raises(ToolError, match="boom"):
        normalize_call_result(_text_result("boom", is_error=True))


def test_normalize_resource_link_and_embedded():
    link: list[types.ContentBlock] = [
        types.ResourceLink(
            type="resource_link", uri=AnyUrl("file:///workspace/a.txt"), name="a.txt"
        )
    ]
    result = types.CallToolResult(content=link)
    assert "a.txt" in normalize_call_result(result).output
    embedded = types.CallToolResult(
        content=[
            types.EmbeddedResource(
                type="resource",
                resource=types.TextResourceContents(
                    uri=AnyUrl("file:///workspace/b.txt"),
                    mimeType="text/plain",
                    text="file body here",
                ),
            )
        ],
    )
    assert "file body here" in normalize_call_result(embedded).output


@pytest.mark.parametrize(
    "mime", ["image/jpeg", "image/jpg", "image/png", "image/gif", "image/webp"]
)
def test_normalize_image_attachment_reaches_model_and_persistence(mime):
    from apps.harness.media.attachments import (
        build_tool_message_content,
        select_persisted_tool_attachments,
    )

    encoded = base64.b64encode(b"image").decode()
    result = types.CallToolResult(
        content=[types.ImageContent(type="image", data=encoded, mimeType=mime)]
    )
    out = normalize_call_result(result)
    assert out.output == "[MCP tool returned no text output]"
    normalized_mime = "image/jpeg" if mime == "image/jpg" else mime
    url = f"data:{normalized_mime};base64,{encoded}"
    assert out.attachments == [
        {"type": "file", "mime": normalized_mime, "url": url, "filename": ""}
    ]
    assert out.metadata["attachments"] == out.attachments
    parts = build_tool_message_content(out.output, out.attachments)
    assert parts[1] == {"type": "image_url", "image_url": {"url": url}}
    assert select_persisted_tool_attachments(out.attachments) == out.attachments


@pytest.mark.parametrize("data", [base64.b64encode(b"a" * 16).decode(), "A" * 64])
def test_normalize_oversize_image_is_descriptor(monkeypatch, data):
    monkeypatch.setattr("apps.harness.mcp_client.results.MAX_MCP_IMAGE_BYTES", 8)

    result = types.CallToolResult(
        content=[types.ImageContent(type="image", data=data, mimeType="image/jpeg")],
    )
    out = normalize_call_result(result)
    assert out.attachments == []
    assert "exceeds" in out.output


@pytest.mark.parametrize("mime", ["image/jpeg", "image/png"])
def test_normalize_mcp_image_rejects_unsupported_and_caps_count(mime):
    encoded = base64.b64encode(b"image").decode()
    result = types.CallToolResult(
        content=[
            types.ImageContent(type="image", data=encoded, mimeType="image/svg+xml"),
            *[
                types.ImageContent(type="image", data=encoded, mimeType=mime)
                for _ in range(3)
            ],
        ]
    )
    out = normalize_call_result(result)
    assert len(out.attachments) == 2
    assert "not supported" in out.output
    assert "omitted" in out.output


def test_embedded_blob_size_never_str_payload():
    blob = "B" * 100
    result = types.CallToolResult(
        content=[
            types.EmbeddedResource(
                type="resource",
                resource=types.BlobResourceContents(
                    uri=AnyUrl("file:///x.bin"),
                    mimeType="application/octet-stream",
                    blob=blob,
                ),
            )
        ]
    )
    out = normalize_call_result(result)
    assert blob not in out.output
    assert "100 chars" in out.output


def _image(data: str, mime: str = "image/png") -> types.ImageContent:
    return types.ImageContent(type="image", data=data, mimeType=mime)


def test_error_results_join_text_blocks_and_are_bounded() -> None:
    result = types.CallToolResult(
        content=[
            types.TextContent(type="text", text="first"),
            _image("AAAA"),
            types.TextContent(type="text", text="x" * 3000),
        ],
        isError=True,
    )
    with pytest.raises(ToolError) as error:
        normalize_call_result(result)
    assert str(error.value).startswith("first\nxxx")
    assert len(str(error.value)) == 2000
    assert error.value.content is None


def test_error_without_text_gets_a_generic_message() -> None:
    with pytest.raises(ToolError, match="MCP tool reported an error"):
        normalize_call_result(types.CallToolResult(content=[], isError=True))


def test_computer_use_errors_keep_a_longer_model_message() -> None:
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text="y" * 5000)],
        isError=True,
        _meta=_COMPUTER_USE_META,
    )
    with pytest.raises(ToolError) as error:
        normalize_call_result(result)
    assert error.value.content == [{"type": "text", "text": "y" * 4000}]


def test_computer_use_results_keep_content_and_bounded_summary_fields() -> None:
    encoded = base64.b64encode(b"png").decode()
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text="done"), _image(encoded)],
        structuredContent={
            "computer_use": {
                "title": "t" * 300,
                "code": "click()",
                "effect_status": "ok",
                "secret": "dropped",
                "duration": 5,
            }
        },
        _meta=_COMPUTER_USE_META,
    )
    out = normalize_call_result(result)
    assert out.content == [
        {"type": "text", "text": "done"},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encoded}"},
        },
    ]
    assert out.metadata["computer_use"] == {
        "title": "t" * 240,
        "code": "click()",
        "effect_status": "ok",
    }
    assert out.output.startswith("done\n{")


def test_computer_use_results_may_have_no_text() -> None:
    result = types.CallToolResult(content=[], _meta=_COMPUTER_USE_META)
    out = normalize_call_result(result)
    assert out.output == ""
    assert out.content == []
    assert out.metadata == {}


def test_plain_results_have_no_model_content_or_summary() -> None:
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text="hi")],
        structuredContent={"computer_use": "not an object"},
    )
    out = normalize_call_result(result)
    assert out.content is None
    assert out.metadata == {}
    assert out.output == 'hi\n{"computer_use": "not an object"}'


def test_structured_content_already_in_the_text_is_not_repeated() -> None:
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text='see {"a": 1} here')],
        structuredContent={"a": 1},
    )
    assert normalize_call_result(result).output == 'see {"a": 1} here'


def test_audio_and_empty_images_become_descriptors() -> None:
    result = types.CallToolResult(
        content=[
            types.AudioContent(type="audio", data="AAAA", mimeType="audio/wav"),
            _image(""),
            _image("@@@@"),
            _image("AAAA", mime=""),
        ]
    )
    assert normalize_call_result(result).output.splitlines() == [
        "[audio content (audio/wav) not supported]",
        "[empty image content]",
        "[image (image/png) with undecodable data]",
        "[image (unknown) not supported]",
    ]


def test_images_within_the_byte_limit_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(results, "MAX_MCP_IMAGE_BYTES", 6)
    encoded = base64.b64encode(b"123456").decode()
    assert normalize_call_result(
        types.CallToolResult(content=[_image(encoded)])
    ).attachments
    assert MAX_MCP_IMAGE_BYTES == 5 * 1024 * 1024


def test_long_embedded_text_is_clipped_and_unlabelled_resources_described() -> None:
    long_text = types.EmbeddedResource(
        type="resource",
        resource=types.TextResourceContents(
            uri=AnyUrl("file:///workspace/big.txt"),
            mimeType="text/plain",
            text="z" * 5000,
        ),
    )
    out = normalize_call_result(types.CallToolResult(content=[long_text])).output
    assert out.startswith(
        "[embedded resource file:///workspace/big.txt (text/plain)]\n"
    )
    assert out.endswith("z" * 4000 + "…")
    assert out.count("z") == 4000
    blank = types.EmbeddedResource(
        type="resource",
        resource=types.TextResourceContents(uri=AnyUrl("file:///e"), text="   "),
    )
    empty_blob = types.EmbeddedResource(
        type="resource",
        resource=types.BlobResourceContents(
            uri=AnyUrl("file:///b"), mimeType="image/png", blob=""
        ),
    )
    assert normalize_call_result(
        types.CallToolResult(content=[blank, empty_blob])
    ).output.splitlines() == [
        "[embedded resource: file:///e]",
        "[embedded resource: file:///b]",
    ]


def test_resource_links_without_a_name_show_their_uri() -> None:
    link = types.ResourceLink(
        type="resource_link", uri=AnyUrl("https://x.test/doc"), name=""
    )
    assert normalize_call_result(types.CallToolResult(content=[link])).output == (
        "[resource: https://x.test/doc (https://x.test/doc)]"
    )
