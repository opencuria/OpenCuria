"""Tests for workspace image markdown hydration."""

from __future__ import annotations

import base64

from apps.harness.media.context import hydrate_image_messages
from apps.harness.providers.base import LLMMessage
from tests.apps.harness.support.fakes import TINY_PNG, FakeAccessor


async def test_hydrate_workspace_image_adds_data_url() -> None:
    """Image markdown becomes text plus image_url provider parts."""
    png_bytes = TINY_PNG
    accessor = FakeAccessor(files={"/workspace/cat.png": png_bytes})
    content = "see ![cat](/workspace/cat.png)"
    hydrated = (
        await hydrate_image_messages(
            [LLMMessage(role="user", content=content)], accessor
        )
    )[0].content
    assert isinstance(hydrated, list)
    assert hydrated[0] == {"type": "text", "text": "see "}
    assert hydrated[1] == {"type": "text", "text": "![cat](/workspace/cat.png)"}
    url = hydrated[2]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == png_bytes


async def test_hydrate_missing_image_keeps_text_only() -> None:
    """Missing files are skipped without raising."""
    accessor = FakeAccessor(files={})
    content = "see ![cat](/workspace/missing.png)"
    hydrated = (
        await hydrate_image_messages(
            [LLMMessage(role="user", content=content)], accessor
        )
    )[0].content
    assert isinstance(hydrated, str)
    assert hydrated.startswith(content)
    assert "Image not loaded" in hydrated


async def test_hydrate_skips_remote_and_escape_images() -> None:
    """HTTPS and sandbox-escaping dests stay plain text."""
    accessor = FakeAccessor(files={"/workspace/cat.png": b"x"})
    remote = "see ![x](https://example.com/a.png)"
    assert (
        await hydrate_image_messages(
            [LLMMessage(role="user", content=remote)], accessor
        )
    )[0].content == remote
    escaped = "![x](../etc/passwd.png)"
    assert (
        await hydrate_image_messages(
            [LLMMessage(role="user", content=escaped)], accessor
        )
    )[0].content == escaped
    outside = "![x](/tmp/x.png)"
    assert (
        await hydrate_image_messages(
            [LLMMessage(role="user", content=outside)], accessor
        )
    )[0].content == outside


def test_images_helpers_map_and_cap_attachments() -> None:
    """Image/file helpers map image_url + file parts, keep filename, cap."""
    from apps.harness.media.attachments import (
        build_tool_message_content,
        select_persisted_tool_attachments,
        tool_message_file_parts,
        tool_message_image_parts,
    )
    from apps.harness.media.limits import TOOL_ATTACHMENT_MAX_CHARS

    attachments = [
        {
            "type": "file",
            "mime": "image/png",
            "url": "data:image/png;base64,AAAA",
            "filename": "cat.png",
        },
        {
            "type": "file",
            "mime": "application/pdf",
            "url": "data:application/pdf;base64,BBBB",
            "filename": "doc.pdf",
        },
    ]
    assert tool_message_image_parts(attachments) == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    ]
    assert tool_message_file_parts(attachments) == [
        {
            "type": "file",
            "mime": "application/pdf",
            "url": "data:application/pdf;base64,BBBB",
            "filename": "doc.pdf",
        }
    ]
    assert tool_message_file_parts([attachments[0]]) == []
    content = build_tool_message_content("PDF read successfully", attachments[1:])
    assert isinstance(content, list)
    assert {"type": "text", "text": "PDF read successfully"} in content
    assert {
        "type": "file",
        "mime": "application/pdf",
        "url": "data:application/pdf;base64,BBBB",
        "filename": "doc.pdf",
    } in content
    assert build_tool_message_content("nothing", []) == "nothing"
    kept = select_persisted_tool_attachments(attachments)
    assert [item["mime"] for item in kept] == ["image/png", "application/pdf"]
    assert [item["filename"] for item in kept] == ["cat.png", "doc.pdf"]
    without_filename = [
        {"type": "file", "mime": "image/png", "url": "data:image/png;base64,AAAA"}
    ]
    assert select_persisted_tool_attachments(without_filename)[0]["filename"] == ""
    non_string = [
        {
            "type": "file",
            "mime": "image/png",
            "url": "data:image/png;base64,AAAA",
            "filename": 123,
        }
    ]
    assert select_persisted_tool_attachments(non_string)[0]["filename"] == ""
    oversized = [
        {
            "type": "file",
            "mime": "image/png",
            "url": "data:image/png;base64," + ("A" * (TOOL_ATTACHMENT_MAX_CHARS + 1)),
        }
    ]
    assert select_persisted_tool_attachments(oversized) == []
