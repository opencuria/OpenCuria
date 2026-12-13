"""MIME guesses for workspace files fall back to binary."""

from __future__ import annotations

from apps.harness.access.file_types import DirEntry, FileContent, guess_mime_type


def test_known_extensions_and_the_binary_fallback():
    assert guess_mime_type("/workspace/a.png") == "image/png"
    assert guess_mime_type("notes.txt") == "text/plain"
    assert guess_mime_type("Makefile") == "application/octet-stream"
    assert guess_mime_type("archive.unknownext") == "application/octet-stream"


def test_file_values_default_to_empty_binary_content():
    assert FileContent() == FileContent(b"", 0, False, "application/octet-stream")
    assert DirEntry("a", "/a") == DirEntry("a", "/a", is_dir=False, size=0)
