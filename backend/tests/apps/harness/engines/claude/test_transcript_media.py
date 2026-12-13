"""Stored Claude transcripts never keep inline media bytes."""

from __future__ import annotations

from apps.harness.engines.claude.transcript_media import strip_transcript_media
from apps.harness.media.tool_media import OMITTED_MEDIA_NOTICE

NOTICE = {"type": "text", "text": OMITTED_MEDIA_NOTICE}


def _base64(kind: str) -> dict[str, object]:
    return {
        "type": kind,
        "source": {"type": "base64", "media_type": "x", "data": "QUJD"},
    }


def test_media_blocks_anywhere_in_an_entry_become_a_notice():
    original_image = _base64("image")
    entry: dict[str, object] = {
        "type": "user",
        "message": {
            "content": [
                {"type": "text", "text": "look"},
                original_image,
                {"type": "tool_result", "content": [_base64("document")]},
                {"type": "image", "data": "QUJD", "mimeType": "image/png"},
            ]
        },
    }
    stripped = strip_transcript_media(entry)
    assert stripped["message"]["content"] == [
        {"type": "text", "text": "look"},
        NOTICE,
        {"type": "tool_result", "content": [NOTICE]},
        NOTICE,
    ]
    assert original_image == _base64("image")  # the input is kept


def test_native_read_results_keep_metadata_without_bytes():
    entry = {"type": "image", "file": {"base64": "QUJD", "filePath": "/a.png"}}
    assert strip_transcript_media(entry) == {
        "type": "image",
        "file": {"base64": "", "filePath": "/a.png"},
    }
    pdf = {"type": "pdf", "file": {"base64": "QUJD"}}
    assert strip_transcript_media(pdf)["file"] == {"base64": ""}


def test_references_and_plain_values_stay():
    url = {"type": "image", "source": {"type": "url", "url": "https://x/a.png"}}
    text = {"type": "text", "file": {"base64": "QUJD"}}
    untyped = {"source": {"type": "base64", "data": "QUJD"}}
    for entry in (url, text, untyped):
        assert strip_transcript_media(entry) == entry
