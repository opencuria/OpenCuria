"""Tests for workspace image markdown hydration."""

from __future__ import annotations

import base64

import pytest

from apps.harness.media.context import hydrate_image_messages
from apps.harness.media.formats import sniff_attachment_mime
from apps.harness.media.references import resolve_workspace_image_path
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


def test_resolve_workspace_image_path_relative_and_absolute() -> None:
    """Relative dests resolve under /workspace; remotes and escapes fail."""
    assert resolve_workspace_image_path("cat.png") == "/workspace/cat.png"
    assert resolve_workspace_image_path("./cat.png") == "/workspace/cat.png"
    assert (
        resolve_workspace_image_path("screenshots/login.png")
        == "/workspace/screenshots/login.png"
    )
    assert resolve_workspace_image_path("/workspace/cat.png") == "/workspace/cat.png"
    assert resolve_workspace_image_path('cat.png "kitten"') == "/workspace/cat.png"
    assert resolve_workspace_image_path("https://example.com/a.png") is None
    assert resolve_workspace_image_path("../etc/passwd.png") is None
    assert resolve_workspace_image_path("/srv/x.png") is None
    assert resolve_workspace_image_path("notes.txt") is None
    assert resolve_workspace_image_path("/workspace/clip.mp4") is None


def test_resolve_workspace_image_path_decodes_percent_escapes_once() -> None:
    """Dests are URLs: ``%20`` names a space, and escapes cannot leave."""
    expected = "/workspace/shots/my shot.png"
    assert resolve_workspace_image_path("/workspace/shots/my%20shot.png") == expected
    assert resolve_workspace_image_path("<shots/my shot.png>") == expected
    assert resolve_workspace_image_path("shots/my%20shot.png?v=2") == expected
    assert (
        resolve_workspace_image_path("100%25%20done%231.png")
        == "/workspace/100% done#1.png"
    )
    assert resolve_workspace_image_path("a%252e.png") == "/workspace/a%2e.png"
    assert resolve_workspace_image_path("%2e%2e/etc/passwd.png") is None
    assert resolve_workspace_image_path("%2Ftmp/x.png") is None
    assert resolve_workspace_image_path("bad%ZZ.png") is None
    assert resolve_workspace_image_path("bad%00.png") is None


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


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"GIF89a", "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBP", "image/webp"),
        (b"%PDF-1.7", "application/pdf"),
    ],
)
def test_media_signature_wins_over_stored_mime_and_extension(
    sample: bytes, expected: str
) -> None:
    """Recognized bytes win even when both metadata and filename disagree."""
    assert sniff_attachment_mime(sample, "file.txt", "text/plain") == expected


@pytest.mark.parametrize(
    ("sample", "path", "stored_mime", "expected"),
    [
        (b"unknown", "file.png", "text/plain", "text/plain"),
        (b"unknown", "file.png", "application/octet-stream", "image/png"),
        (b"", "file.pdf", "", "application/pdf"),
        (b"RIFF", "file.bin", "", "application/octet-stream"),
        (b"RIFF\x00\x00\x00\x00WAVE", "file.bin", "", "application/octet-stream"),
        (b"\x89PNG", "file.txt", "", "text/plain"),
    ],
)
def test_unrecognized_media_falls_back_to_metadata_then_extension(
    sample: bytes, path: str, stored_mime: str, expected: str
) -> None:
    """Incomplete signatures and unrelated RIFF files do not become images."""
    assert sniff_attachment_mime(sample, path, stored_mime) == expected
