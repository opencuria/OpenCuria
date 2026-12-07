"""Tests for attachment format detection and canonical Claude media blocks."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from apps.harness.media import formats
from apps.harness.media.formats import (
    content_blocks,
    data_url_block,
    document_block,
    image_block,
    is_pdf_attachment,
    part_blocks,
    sniff_attachment_mime,
)

_PNG = b"\x89PNG\r\n\x1a\nfixture"
_PDF = b"%PDF-1.4\nfixture"


def _b64(payload: bytes) -> str:
    return base64.b64encode(payload).decode("ascii")


def _png_data_url(payload: bytes = _PNG) -> str:
    return "data:image/png;base64," + _b64(payload)


def _pdf_data_url(payload: bytes = _PDF) -> str:
    return "data:application/pdf;base64," + _b64(payload)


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


def test_only_the_pdf_mime_is_a_pdf_attachment() -> None:
    assert is_pdf_attachment("application/pdf")
    assert not is_pdf_attachment("application/PDF")
    assert not is_pdf_attachment("image/png")


def test_data_url_block_maps_image_and_pdf_to_anthropic_shapes() -> None:
    assert data_url_block(_png_data_url()) == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": _b64(_PNG)},
    }
    pdf = data_url_block(_pdf_data_url(), filename="report.pdf")
    assert pdf["type"] == "document"
    assert pdf["source"]["media_type"] == "application/pdf"
    assert pdf["title"] == "report.pdf"


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/image.png",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "data:image/png;base64,not-base64!",
    ],
)
def test_data_url_block_rejects_remote_unsupported_or_invalid_media(value: str) -> None:
    with pytest.raises(ValueError, match=r"media type|valid base64 data URL"):
        data_url_block(value)


def test_image_block_normalizes_jpg_and_case() -> None:
    block = image_block("IMAGE/JPG", _b64(b"\xff\xd8\xffdata"))
    assert block["source"]["media_type"] == "image/jpeg"
    assert image_block("Image/WebP", _b64(b"x"))["source"]["media_type"] == "image/webp"


@pytest.mark.parametrize(
    ("mime", "encoded", "message"),
    [
        ("image/svg+xml", _b64(b"<svg/>"), "Unsupported Claude image media type"),
        ("image/png", "", "per-image input limit"),
        ("image/png", "@@@@", "invalid base64"),
        ("image/png", "AAA", "invalid base64"),
        ("image/png", "====", "invalid base64"),
    ],
)
def test_image_block_refuses_unsupported_empty_or_invalid_payloads(
    mime: str, encoded: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        image_block(mime, encoded)


def test_image_block_refuses_payloads_over_the_per_image_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(formats, "MAX_CLAUDE_IMAGE_BASE64_CHARS", 8)
    assert image_block("image/png", "A" * 8)["source"]["data"] == "A" * 8
    with pytest.raises(ValueError, match="per-image input limit"):
        image_block("image/png", "A" * 12)


def test_document_block_keeps_a_bounded_title_only_when_named() -> None:
    assert "title" not in document_block("application/pdf", _b64(_PDF))
    titled = document_block("Application/PDF", _b64(_PDF), "x" * 300)
    assert titled["title"] == "x" * 255
    assert titled["source"] == {
        "type": "base64",
        "media_type": "application/pdf",
        "data": _b64(_PDF),
    }


@pytest.mark.parametrize(
    ("mime", "payload", "message"),
    [
        ("image/png", _PDF, "Unsupported Claude document media type"),
        ("application/pdf", b"", "Unsupported Claude document media type"),
        ("application/pdf", b"PDF-1.4 without marker", "invalid or exceeds"),
    ],
)
def test_document_block_refuses_other_types_and_non_pdf_bytes(
    mime: str, payload: bytes, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        document_block(mime, _b64(payload))


def test_document_block_refuses_invalid_base64_and_oversized_pdfs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="invalid base64"):
        document_block("application/pdf", "%%%%")
    monkeypatch.setattr(formats, "MAX_CLAUDE_DOCUMENT_BYTES", 12)
    assert document_block("application/pdf", _b64(b"%PDF-1.4\nabc"))
    with pytest.raises(ValueError, match="invalid or exceeds"):
        document_block("application/pdf", _b64(b"%PDF-1.4\nabcd"))
    with pytest.raises(ValueError, match="exceeds the input limit"):
        document_block("application/pdf", "A" * 24)


def test_part_blocks_convert_text_image_and_pdf_parts() -> None:
    assert part_blocks({"type": "text", "text": "hi"}) == [
        {"type": "text", "text": "hi"}
    ]
    assert part_blocks({"type": "text", "text": ""}) == []
    assert part_blocks({"type": "text", "text": 3}) == []
    nested = part_blocks({"type": "image_url", "image_url": {"url": _png_data_url()}})
    flat = part_blocks({"type": "image_url", "image_url": _png_data_url()})
    assert nested == flat
    assert nested[0]["type"] == "image"
    pdf = part_blocks(
        {
            "type": "file",
            "url": _pdf_data_url(),
            "filename": "a.pdf",
            "mime": "APPLICATION/PDF",
        }
    )
    assert pdf[0]["type"] == "document"
    assert pdf[0]["title"] == "a.pdf"
    unnamed = part_blocks({"type": "file", "url": _pdf_data_url()})
    assert "title" not in unnamed[0]


@pytest.mark.parametrize(
    ("part", "message"),
    [
        ("text", "must be an object"),
        ({"type": "image_url", "image_url": {"url": 3}}, "has no data URL"),
        ({"type": "image_url", "image_url": _pdf_data_url()}, "must contain an image"),
        ({"type": "file"}, "has no data URL"),
        ({"type": "file", "url": _png_data_url()}, "must contain a PDF"),
        (
            {"type": "file", "url": _pdf_data_url(), "mime": "text/plain"},
            "does not match",
        ),
        ({"type": "audio"}, "Unsupported Claude message part: audio"),
        ({}, "Unsupported Claude message part: unknown"),
    ],
)
def test_part_blocks_refuse_malformed_or_mismatched_parts(
    part: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        part_blocks(part)


def test_content_blocks_accept_text_lists_and_nothing() -> None:
    assert content_blocks(None) == []
    assert content_blocks("") == []
    assert content_blocks("hello") == [{"type": "text", "text": "hello"}]
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": "look"},
        {"type": "text", "text": ""},
        {"type": "image_url", "image_url": {"url": _png_data_url()}},
    ]
    assert [block["type"] for block in content_blocks(parts)] == ["text", "image"]
    with pytest.raises(ValueError, match="valid base64 data URL"):
        content_blocks([{"type": "image_url", "image_url": "https://x.test/a.png"}])
