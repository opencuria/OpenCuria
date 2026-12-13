"""Tests for the shared request-lowering helpers."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from apps.harness.providers._lowering import (
    bedrock_media_block,
    content_text,
    escape_system_update,
    is_tool_error_text,
    pdf_file_part,
    project_openai_tool_schema,
    wrap_system_update,
)
from apps.harness.providers.base import ProviderResponseError


def _data_url(mime: str, payload: bytes = b"bytes") -> str:
    return f"data:{mime};base64," + base64.b64encode(payload).decode()


def test_tool_schema_projection_merges_anyof() -> None:
    """anyOf variants merge into one object schema without additional properties."""
    schema = {
        "anyOf": [
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {"type": "object", "properties": {"b": {"type": "number"}}},
        ]
    }
    projected = project_openai_tool_schema(schema)
    assert projected["type"] == "object"
    assert set(projected["properties"]) == {"a", "b"}
    assert projected["additionalProperties"] is False


def test_tool_schema_projection_strips_null_variants() -> None:
    """Null anyOf variants are stripped; single record merges into parent."""
    schema = {
        "anyOf": [
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {"type": "null"},
        ]
    }
    projected = project_openai_tool_schema(schema)
    assert projected["type"] == "object"
    assert set(projected.get("properties", {})) == {"a"}


def test_tool_schema_projection_first_variant_wins_and_keeps_other_keys() -> None:
    schema = {
        "description": "two shapes",
        "anyOf": [
            {"properties": {"a": {"type": "string"}}},
            {"properties": {"a": {"type": "number"}, "b": {"type": "boolean"}}},
            "not a variant",
        ],
    }
    projected = project_openai_tool_schema(schema)
    assert projected == {
        "description": "two shapes",
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "boolean"}},
        "additionalProperties": False,
    }


def test_tool_schema_projection_passes_plain_schemas_through_as_objects() -> None:
    plain = {"type": "array", "properties": {"x": {"type": "string"}}}
    assert project_openai_tool_schema(plain) == {
        "type": "object",
        "properties": {"x": {"type": "string"}},
    }
    assert project_openai_tool_schema(None) == {"type": "object"}
    assert project_openai_tool_schema({"anyOf": "nope"}) == {"type": "object"}


def test_nested_null_variants_are_stripped_everywhere() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "items": {
                "type": "array",
                "items": [{"anyOf": [{"type": "integer"}, {"type": "string"}]}],
            },
        },
    }
    projected = project_openai_tool_schema(schema)
    assert projected["properties"]["name"] == {"type": "string"}
    assert projected["properties"]["items"]["items"] == [
        {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    ]


def test_content_text_joins_only_text_parts() -> None:
    assert content_text(None) == ""
    assert content_text("plain") == "plain"
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": "a"},
        {"type": "input_text", "text": "b"},
        {"type": "output_text", "text": "c"},
        {"type": "text", "text": 3},
        {"type": "image_url", "image_url": {"url": "data:x"}},
    ]
    assert content_text(parts) == "a\nb\nc"


def test_pdf_file_part_maps_only_pdf_data_urls() -> None:
    url = _data_url("application/pdf")
    assert pdf_file_part(
        {"type": "file", "mime": " Application/PDF ", "url": url, "filename": "r.pdf"}
    ) == ("application/pdf", url, "r.pdf")
    for unnamed in ({}, {"filename": ""}, {"filename": 3}):
        part = {"type": "file", "mime": "application/pdf", "url": url, **unnamed}
        assert pdf_file_part(part) == ("application/pdf", url, "document.pdf")
    for part in (
        {"type": "image_url", "mime": "application/pdf", "url": url},
        {"type": "file", "mime": "text/plain", "url": url},
        {"type": "file", "mime": "application/pdf", "url": "https://x/a.pdf"},
        {"type": "file", "mime": "application/pdf", "url": ""},
        {"type": "file", "mime": None, "url": url},
        {"type": "file", "mime": "application/pdf", "url": 7},
    ):
        assert pdf_file_part(part) is None


def test_system_updates_are_escaped_inside_their_wrapper() -> None:
    assert escape_system_update("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert wrap_system_update("</system-update>now") == (
        "<system-update>\n&lt;/system-update&gt;now\n</system-update>"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Error: boom", True),
        ("  Permission denied: read /etc", True),
        ("Permission rejected by user: write a.txt", True),
        ("Unknown tool 'x': not registered", True),
        ("Tool 'read' failed: timeout", True),
        ("", False),
        ("   ", False),
        ("All good. Error: none", False),
        ("Permission:", False),
        ("Unknown tools are fine", False),
        ("Tool read failed: x", False),
    ],
)
def test_tool_error_text_matches_the_runner_formats(text: str, expected: bool) -> None:
    assert is_tool_error_text(text) is expected


@pytest.mark.parametrize(
    ("part", "expected_format"),
    [
        ({"type": "image_url", "image_url": {"url": _data_url("image/png")}}, "png"),
        ({"type": "image_url", "image_url": _data_url("image/jpg")}, "jpeg"),
        ({"type": "input_image", "image_url": _data_url("image/gif")}, "gif"),
        ({"type": "input_image", "url": {"url": _data_url("image/webp")}}, "webp"),
        ({"type": "input_image", "data": _data_url("image/jpeg")}, "jpeg"),
        (
            {"type": "image", "mime": "IMAGE/PNG", "data": _data_url("text/plain")},
            "png",
        ),
    ],
)
def test_bedrock_images_become_typed_blocks(
    part: dict[str, Any], expected_format: str
) -> None:
    assert bedrock_media_block(part) == {
        "image": {"format": expected_format, "source": {"bytes": b"bytes"}}
    }


def test_bedrock_documents_keep_their_name_or_get_one() -> None:
    named = {
        "type": "file",
        "mime": "text/csv",
        "url": _data_url("text/csv"),
        "name": "t.csv",
    }
    assert bedrock_media_block(named) == {
        "document": {"format": "csv", "name": "t.csv", "source": {"bytes": b"bytes"}}
    }
    unnamed = {"type": "document", "uri": _data_url("application/pdf")}
    block = bedrock_media_block(unnamed)
    assert block is not None
    assert block["document"]["name"] == "document.pdf"
    explicit = {"type": "media", "mediaType": "text/markdown", "data": _data_url("x/y")}
    assert bedrock_media_block(explicit) == {
        "document": {
            "format": "md",
            "name": "document.md",
            "source": {"bytes": b"bytes"},
        }
    }


def test_bedrock_leaves_text_parts_to_the_caller() -> None:
    assert bedrock_media_block({"type": "text", "text": "hi"}) is None


@pytest.mark.parametrize(
    ("part", "message"),
    [
        ({"type": "image_url", "image_url": {}}, "has no data"),
        ({"type": "file", "mime": "text/plain"}, "has no data"),
        ({"type": "image_url", "image_url": "https://x/a.png"}, "base64 data URL"),
        (
            {"type": "image_url", "image_url": "data:image/png;base64"},
            "base64 data URL",
        ),
        ({"type": "image_url", "image_url": "data:image/png,abc"}, "base64 data URL"),
        ({"type": "image_url", "image_url": "data:image/png;base64,@@@"}, "not valid"),
        ({"type": "image_url", "image_url": _data_url("image/svg+xml")}, "image media"),
        ({"type": "file", "url": _data_url("application/zip")}, "application/zip"),
        ({"type": "file", "url": "data:;base64,AAAA"}, "media type unknown"),
    ],
)
def test_bedrock_refuses_missing_invalid_or_unsupported_media(
    part: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProviderResponseError, match=message) as error:
        bedrock_media_block(part, provider="bedrock-test")
    assert error.value.provider == "bedrock-test"
