"""HTTPS-only downloads of pinned images and installers."""

from __future__ import annotations

import io
import urllib.error
import urllib.request

import pytest

from src.runtime.qemu import downloads


@pytest.mark.parametrize(
    "url",
    [
        "http://cloud-images.ubuntu.com/image.img",
        "file:///etc/passwd",
        "ftp://example.com/image.img",
        "data:text/plain,secret",
    ],
)
def test_other_schemes_are_refused_before_any_request(url, monkeypatch):
    monkeypatch.setattr(
        downloads, "_https_opener", lambda: pytest.fail("no request is made")
    )

    with pytest.raises(ValueError, match="HTTPS only"):
        downloads.download(url, io.BytesIO(), timeout=1)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://example.com/x"])
def test_the_opener_has_no_handler_for_local_or_plain_schemes(url):
    opener = downloads._https_opener()
    handlers = {type(handler) for handler in vars(opener)["handlers"]}

    assert urllib.request.HTTPSHandler in handlers
    assert not handlers & {
        urllib.request.FileHandler,
        urllib.request.FTPHandler,
        urllib.request.DataHandler,
        urllib.request.HTTPHandler,
    }
    # Also what a redirect would ask for: only HTTPS targets are opened.
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        opener.open(url, timeout=1)


def test_the_body_is_copied_into_the_destination(monkeypatch):
    class Response(io.BytesIO):
        pass

    opened = []

    class Opener:
        def open(self, url, timeout):
            opened.append((url, timeout))
            return Response(b"image-bytes")

    monkeypatch.setattr(downloads, "_https_opener", Opener)
    destination = io.BytesIO()

    downloads.download("https://example.com/image.img", destination, timeout=300)

    assert destination.getvalue() == b"image-bytes"
    assert opened == [("https://example.com/image.img", 300)]
