"""Tests for private staging of validated MCP PDF attachments."""

from __future__ import annotations

import base64
import hashlib

import pytest
from typing_extensions import override

from apps.harness.engines.claude import materializer
from apps.harness.engines.claude.materializer import (
    MAX_STAGED_ATTACHMENT_COUNT,
    decode_data_url,
    decode_pdf_attachment,
    stage_pdf_attachments,
)
from tests.apps.harness.support.fakes import FakeAccessor


def test_pdf_attachment_validation_rejects_bad_and_unsupported_payloads() -> None:
    payload = b"%PDF-1.7\nfixture"
    attachment = {
        "mime": "application/pdf",
        "url": "data:application/pdf;base64," + base64.b64encode(payload).decode(),
    }
    assert decode_pdf_attachment(attachment) == payload
    assert (
        decode_pdf_attachment({**attachment, "url": "https://example.test/a.pdf"})
        is None
    )
    assert (
        decode_pdf_attachment({**attachment, "url": "data:application/pdf;base64,%%%"})
        is None
    )
    assert decode_pdf_attachment({**attachment, "mime": "text/plain"}) is None


def _url(mime: str, payload: bytes) -> str:
    return f"data:{mime};base64," + base64.b64encode(payload).decode()


def test_data_urls_must_match_the_mime_and_the_bound() -> None:
    payload = b"%PDF-1.4 body"
    encoded = base64.b64encode(payload).decode()
    url = _url("application/pdf", payload)
    assert decode_data_url(url, "application/pdf", 64) == (payload, encoded)
    assert decode_data_url(_url("Application/PDF", payload), "application/pdf", 64) == (
        payload,
        encoded,
    )
    assert decode_data_url(url, "image/png", 64) is None
    assert decode_data_url(url, "application/pdf", len(payload) - 1) is None
    assert decode_data_url(url, "application/pdf", len(payload)) is not None
    assert decode_data_url(b"data:", "application/pdf", 64) is None
    assert decode_data_url(url + " ", "application/pdf", 64) is None


def test_oversized_encodings_are_refused_before_decoding(monkeypatch) -> None:
    decoded: list[str] = []
    monkeypatch.setattr(
        materializer.base64,
        "b64decode",
        lambda value, validate: decoded.append(value) or b"",
    )
    assert decode_data_url("data:a/b;base64," + "A" * 400, "a/b", 100) is None
    assert decoded == []


def test_pdf_attachments_need_the_pdf_magic_and_mime_spelling() -> None:
    pdf = {"mime": " Application/PDF ", "url": _url("application/pdf", b"%PDF-1")}
    assert decode_pdf_attachment(pdf) == b"%PDF-1"
    fake = {"mime": "application/pdf", "url": _url("application/pdf", b"<html>")}
    assert decode_pdf_attachment(fake) is None


class Accessor(FakeAccessor):
    def __init__(self) -> None:
        super().__init__()
        self.modes: dict[str, int] = {}

    @override
    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        await super().write_file(path, content, mode)
        self.modes[path] = mode


def _pdf(number: int) -> dict[str, object]:
    payload = b"%PDF-1.7 " + str(number).encode()
    return {"mime": "application/pdf", "url": _url("application/pdf", payload)}


async def _stage(attachments, accessor: Accessor, made: list[str]) -> list[str]:
    async def ensure(directory: str) -> None:
        made.append(directory)

    return await stage_pdf_attachments(
        accessor=accessor,
        root="/workspace/.run",
        attachments=attachments,
        ensure_directory=ensure,
    )


async def test_pdfs_are_staged_privately_under_opaque_names() -> None:
    accessor, made = Accessor(), []
    junk = {"mime": "text/plain", "url": _url("text/plain", b"x")}
    paths = await _stage([junk, _pdf(1), _pdf(2)], accessor, made)
    assert made == ["/workspace/.run/config/attachments"]
    first = hashlib.sha256(b"%PDF-1.7 1").hexdigest()
    assert paths[0] == f"/workspace/.run/config/attachments/{first}.pdf"
    assert len(paths) == 2
    assert accessor.written[paths[0]] == b"%PDF-1.7 1"
    assert set(accessor.modes.values()) == {0o600}


async def test_nothing_is_created_without_a_valid_pdf() -> None:
    accessor, made = Accessor(), []
    junk = {"mime": "application/pdf", "url": "https://example.test/a.pdf"}
    assert await _stage([junk], accessor, made) == []
    assert made == []
    assert accessor.written == {}


async def test_staging_is_bounded_in_count_and_size(monkeypatch) -> None:
    accessor, made = Accessor(), []
    many = [_pdf(n) for n in range(MAX_STAGED_ATTACHMENT_COUNT + 2)]
    assert len(await _stage(many, accessor, made)) == MAX_STAGED_ATTACHMENT_COUNT
    monkeypatch.setattr(
        materializer, "MAX_STAGED_ATTACHMENT_TOTAL_BYTES", 2 * len(b"%PDF-1.7 1")
    )
    assert len(await _stage([_pdf(1), _pdf(2)], Accessor(), [])) == 2
    with pytest.raises(ValueError, match="aggregate media limit"):
        await _stage([_pdf(1), _pdf(2), _pdf(3)], Accessor(), [])
