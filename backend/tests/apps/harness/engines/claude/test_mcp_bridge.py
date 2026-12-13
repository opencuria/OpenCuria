"""Tests for bounded conversion of MCP media results to Claude MCP content."""

from __future__ import annotations

import base64

import pytest

from apps.harness.engines.claude import mcp_bridge
from apps.harness.engines.claude.mcp_bridge import (
    MAX_MCP_ATTACHMENT_COUNT,
    mcp_attachment_content,
    sanitize_mcp_attachments,
)
from tests.apps.harness.support.fakes import TINY_PNG, FakeAccessor

PDF = b"%PDF-1.7 report"


def _attachment(mime: str, payload: bytes, filename: str = "") -> dict[str, str]:
    url = f"data:{mime};base64," + base64.b64encode(payload).decode()
    return {"mime": mime, "url": url, "filename": filename}


def test_supported_images_and_pdfs_are_kept_with_safe_names() -> None:
    safe = sanitize_mcp_attachments(
        [
            _attachment("image/png", TINY_PNG, "C:\\Users\\me\\shot.png"),
            _attachment("application/pdf", PDF, "../../etc/" + "r" * 300 + ".pdf"),
        ]
    )
    assert safe[0] == {
        "type": "file",
        "mime": "image/png",
        "url": _attachment("image/png", TINY_PNG)["url"],
        "filename": "shot.png",
    }
    assert safe[1]["mime"] == "application/pdf"
    assert safe[1]["filename"] == ("r" * 300 + ".pdf")[:255]


def test_jpg_spelling_is_normalized() -> None:
    (safe,) = sanitize_mcp_attachments([_attachment("image/jpg", TINY_PNG)])
    assert safe["mime"] == "image/jpeg"
    assert safe["url"].startswith("data:image/jpeg;base64,")


@pytest.mark.parametrize(
    "attachment",
    [
        "not-a-mapping",
        _attachment("text/html", b"<script>"),
        _attachment("image/png", b""),
        _attachment("application/pdf", b"<html>not a pdf"),
        {"mime": "image/png", "url": "https://example.test/remote.png"},
        {**_attachment("image/png", TINY_PNG), "mime": "image/gif"},
    ],
    ids=["non-dict", "unsupported", "empty", "fake-pdf", "remote", "mime-mismatch"],
)
def test_unusable_attachments_are_dropped(attachment) -> None:
    assert sanitize_mcp_attachments([attachment]) == []


def test_attachments_are_bounded_in_count_and_size(monkeypatch) -> None:
    many = [_attachment("image/png", TINY_PNG)] * (MAX_MCP_ATTACHMENT_COUNT + 3)
    assert len(sanitize_mcp_attachments(many)) == MAX_MCP_ATTACHMENT_COUNT
    assert sanitize_mcp_attachments(None) == []
    monkeypatch.setattr(mcp_bridge, "MAX_MCP_ATTACHMENT_TOTAL_BYTES", 2 * len(PDF))
    assert len(sanitize_mcp_attachments([_attachment("application/pdf", PDF)] * 2)) == 2
    with pytest.raises(ValueError, match="aggregate media limit"):
        sanitize_mcp_attachments([_attachment("application/pdf", PDF)] * 3)


async def test_images_become_blocks_and_pdfs_staged_notices() -> None:
    accessor = FakeAccessor()
    made: list[str] = []

    async def ensure(directory: str) -> None:
        made.append(directory)

    content = await mcp_attachment_content(
        [_attachment("image/png", TINY_PNG), _attachment("application/pdf", PDF)],
        accessor=accessor,
        managed_root="/workspace/.run",
        ensure_directory=ensure,
    )
    assert content[0] == {
        "type": "image",
        "data": base64.b64encode(TINY_PNG).decode(),
        "mimeType": "image/png",
    }
    (path,) = accessor.written
    assert accessor.written[path] == PDF
    assert content[1] == {
        "type": "text",
        "text": (
            f"A PDF attachment was staged in the run-private workspace at {path}. "
            "Use the native Read tool to inspect it."
        ),
    }
    assert made == ["/workspace/.run/config/attachments"]


async def test_images_alone_stage_nothing() -> None:
    accessor = FakeAccessor()

    async def ensure(directory: str) -> None:
        raise AssertionError("no directory needed")

    content = await mcp_attachment_content(
        [_attachment("image/png", TINY_PNG)],
        accessor=accessor,
        managed_root="/workspace/.run",
        ensure_directory=ensure,
    )
    assert [block["type"] for block in content] == ["image"]
    assert accessor.written == {}
