"""Tests for the isolated PDF text worker: bounds, refusals and its JSON answer."""

from __future__ import annotations

import io
import json
import resource
from types import SimpleNamespace

import pytest

from apps.harness.engines.shared import pdf_worker
from tests.apps.harness.engines.shared.pdf_fixtures import pdf_bytes


def test_text_of_every_page_is_extracted() -> None:
    text = pdf_worker.extract(pdf_bytes("Quarterly report", pages=2))
    assert text.count("Quarterly report") == 2


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (b"not a pdf", "invalid or exceeds the input limit"),
        (b"%PDF-" + b"x" * pdf_worker.MAX_INPUT, "invalid or exceeds the input limit"),
        (pdf_bytes(encrypted=True), "Encrypted PDF is unsupported"),
        (pdf_bytes(pages=pdf_worker.MAX_PAGES + 1), "100-page limit"),
        (pdf_bytes(text=""), "no extractable text"),
    ],
    ids=["not-pdf", "too-large", "encrypted", "too-many-pages", "image-only"],
)
def test_unsupported_documents_are_refused(payload: bytes, match: str) -> None:
    with pytest.raises(pdf_worker.PDFExtractionError, match=match):
        pdf_worker.extract(payload)


def test_pages_up_to_the_limit_are_read() -> None:
    assert pdf_worker.extract(pdf_bytes("p", pages=pdf_worker.MAX_PAGES))


def test_text_limit_spans_all_pages(monkeypatch) -> None:
    payload = pdf_bytes("abcdefgh", pages=3)
    monkeypatch.setattr(pdf_worker, "MAX_TEXT", 3 * len("abcdefgh\n"))
    assert pdf_worker.extract(payload)
    monkeypatch.setattr(pdf_worker, "MAX_TEXT", 3 * len("abcdefgh\n") - 1)
    with pytest.raises(pdf_worker.PDFExtractionError, match="512 KiB text limit"):
        pdf_worker.extract(payload)


def _run_main(
    monkeypatch, capsys, payload: bytes
) -> tuple[dict[str, str], list[tuple[object, ...]]]:
    events: list[tuple[object, ...]] = []

    class Stdin(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            events.append(("read", size))
            return super().read(size)

    monkeypatch.setattr(
        pdf_worker.resource,
        "setrlimit",
        lambda limit, values: events.append(("limit", limit, values)),
    )
    monkeypatch.setattr(pdf_worker.sys, "stdin", SimpleNamespace(buffer=Stdin(payload)))
    pdf_worker.main()
    return json.loads(capsys.readouterr().out), events


def test_limits_are_applied_before_any_input_is_read(monkeypatch, capsys) -> None:
    answer, events = _run_main(monkeypatch, capsys, pdf_bytes("ok"))
    assert answer == {"text": "ok"}
    assert events == [
        ("limit", resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024)),
        ("limit", resource.RLIMIT_CPU, (5, 6)),
        ("limit", resource.RLIMIT_FSIZE, (0, 0)),
        ("limit", resource.RLIMIT_NOFILE, (32, 32)),
        ("read", pdf_worker.MAX_INPUT + 1),
    ]


def test_public_refusals_keep_their_message(monkeypatch, capsys) -> None:
    answer, _ = _run_main(monkeypatch, capsys, pdf_bytes(encrypted=True))
    assert answer == {
        "error": "Encrypted PDF is unsupported; provide an unencrypted PDF"
    }


def test_parser_failures_never_leak_their_details(monkeypatch, capsys) -> None:
    def explode(payload: bytes) -> str:
        raise KeyError("/Secret object 12 0 R")

    monkeypatch.setattr(pdf_worker, "extract", explode)
    answer, _ = _run_main(monkeypatch, capsys, b"%PDF-1.7")
    assert answer == {"error": "PDF is malformed or exceeds extraction resource limits"}


def test_malformed_documents_get_the_generic_refusal(monkeypatch, capsys) -> None:
    answer, _ = _run_main(monkeypatch, capsys, b"%PDF-1.7 garbage")
    assert answer == {"error": "PDF is malformed or exceeds extraction resource limits"}


def test_unexpected_failures_end_the_worker(monkeypatch, capsys) -> None:
    """Only parse failures are answered; anything else is a worker crash."""

    def explode(payload: bytes) -> str:
        raise SystemError("interpreter state")

    monkeypatch.setattr(pdf_worker, "extract", explode)
    with pytest.raises(SystemError):
        _run_main(monkeypatch, capsys, b"%PDF-1.7")


def test_text_limit_counts_bytes_not_characters(monkeypatch) -> None:
    payload = pdf_bytes("éèê")
    text = pdf_worker.extract(payload)
    size = len((text + "\n").encode("utf-8"))
    assert size > len(text) + 1
    monkeypatch.setattr(pdf_worker, "MAX_TEXT", size)
    assert pdf_worker.extract(payload) == text
    monkeypatch.setattr(pdf_worker, "MAX_TEXT", size - 1)
    with pytest.raises(pdf_worker.PDFExtractionError, match="text limit"):
        pdf_worker.extract(payload)
