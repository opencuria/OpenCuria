"""Previews: tiny blurred JPEG thumbnails of images and videos, cached."""

from __future__ import annotations

import io
import json
import shutil

import pytest
from PIL import Image

from apps.workspace_files.services import thumbnails
from tests.apps.workspace_files.conftest import call, run_in_guest

pytestmark = pytest.mark.django_db(transaction=True)


def _png(width: int = 300, height: int = 200) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _api(url: str) -> str:
    return f"/api/v1{url}"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_thumbnails_are_tiny_blurred_jpegs_and_cached(file_world):
    (file_world.root / "photo.png").write_bytes(_png())
    link = file_world.links("/workspace/photo.png")["/workspace/photo.png"]
    status, headers, body = call("GET", _api(link["thumbnail_url"]))
    assert status == 200
    assert headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(body)) as image:
        assert max(image.size) <= thumbnails.THUMBNAIL_EDGE
        assert image.size[0] > image.size[1]
    opened = len(file_world.accessor.streams)
    assert call("GET", _api(link["thumbnail_url"]))[2] == body
    assert len(file_world.accessor.streams) == opened


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_thumbnails_of_jpegs_and_videos(file_world):
    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), (30, 30, 200)).save(buffer, format="JPEG")
    (file_world.root / "photo.jpg").write_bytes(buffer.getvalue())
    for name, duration in (("clip.mp4", "3"), ("blip.mp4", "0.2")):
        run_in_guest(
            file_world.root,
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration}:size=320x180:rate=25",
            "-pix_fmt",
            "yuv420p",
            f"/workspace/{name}",
        )
    links = file_world.links(
        "/workspace/photo.jpg", "/workspace/clip.mp4", "/workspace/blip.mp4"
    )
    for path, link in links.items():
        status, _, body = call("GET", _api(link["thumbnail_url"]))
        assert status == 200, path
        with Image.open(io.BytesIO(body)) as image:
            assert image.format == "JPEG", path
            assert image.size[0] > image.size[1], path


def test_image_thumbnails_without_ffmpeg_are_rendered_by_the_backend(file_world):
    file_world.accessor.hide_ffmpeg = True
    (file_world.root / "photo.png").write_bytes(_png(120, 240))
    (file_world.root / "clip.mp4").write_bytes(b"not a video")
    links = file_world.links(
        "/workspace/photo.png", "/workspace/clip.mp4", "/workspace/a.txt"
    )
    status, _, body = call("GET", _api(links["/workspace/photo.png"]["thumbnail_url"]))
    assert status == 200
    with Image.open(io.BytesIO(body)) as image:
        assert image.size[1] == thumbnails.THUMBNAIL_EDGE
        assert image.size[0] < image.size[1]
    status, _, body = call("GET", _api(links["/workspace/clip.mp4"]["thumbnail_url"]))
    assert status == 404
    assert json.loads(body)["code"] == "no_thumbnail"
