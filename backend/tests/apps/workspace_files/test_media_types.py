"""Tests for classifying workspace files by name, like the clients do."""

from __future__ import annotations

import pytest

from apps.workspace_files.media_types import (
    ARCHIVE_TYPE,
    MediaType,
    extension,
    media_type,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("/workspace/src/App.TSX", "tsx"),
        ("archive.tar.gz", "gz"),
        ("/workspace/Makefile", "makefile"),
        ("Dockerfile", "dockerfile"),
        ("/workspace/.env", ""),
        ("README", ""),
        ("dir.d/file", ""),
        (".bashrc.bak", "bak"),
    ],
)
def test_extensions_are_lower_case_or_special_file_names(
    name: str, expected: str
) -> None:
    """Dot files without a second dot and unknown bare names have none."""
    assert extension(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("shot.PNG", MediaType("image", "image/png", inline=True)),
        ("logo.svg", MediaType("image", "image/svg+xml", inline=True)),
        ("photo.heic", MediaType("image", "image/heic", inline=False)),
        ("scan.tiff", MediaType("image", "image/tiff", inline=False)),
        ("clip.mp4", MediaType("video", "video/mp4", inline=True)),
        ("doc.pdf", MediaType("pdf", "application/pdf", inline=True)),
        ("notes.md", MediaType("text", "text/plain; charset=utf-8", inline=True)),
        ("Makefile", MediaType("text", "text/plain; charset=utf-8", inline=True)),
        ("app.exe", MediaType("binary", "application/octet-stream", inline=False)),
        ("noext", MediaType("binary", "application/octet-stream", inline=False)),
    ],
)
def test_files_are_classified_by_extension(name: str, expected: MediaType) -> None:
    """Only types browsers render are inline; text is always served as plain."""
    assert media_type(name) == expected


def test_audio_is_inline_and_archives_download() -> None:
    """Audio plays inline; the folder archive is a gzip download."""
    audio = media_type("voice.mp3")

    assert (audio.kind, audio.inline) == ("audio", True)
    assert audio.content_type.startswith("audio/")
    assert MediaType("binary", "application/gzip", inline=False) == ARCHIVE_TYPE


def test_html_is_never_served_as_html() -> None:
    """Workspace HTML is text or a download, never rendered by the browser."""
    assert media_type("index.html").content_type != "text/html"
