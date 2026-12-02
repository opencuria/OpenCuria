"""Small blurred previews of workspace images and videos."""

from __future__ import annotations

import asyncio
import hashlib
import io

from django.core.cache import cache

from apps.workspace_files.media_types import media_type
from apps.workspace_files.services import guest_scripts, tokens
from apps.workspace_files.services.transfers import (
    MEBIBYTE,
    FileAccessError,
    GuestStreams,
    bounded_body,
    collect,
    guest_error,
)

#: Blurred previews fit in a square of this many pixels.
THUMBNAIL_EDGE = 48
THUMBNAIL_MAX_BYTES = 64 * 1024
#: Images decoded by the backend when the guest has no ffmpeg.
THUMBNAIL_IMAGE_SOURCE_MAX_BYTES = 32 * MEBIBYTE
THUMBNAIL_IMAGE_MAX_PIXELS = 50_000_000
THUMBNAIL_CACHE_SECONDS = 7 * 24 * 3600
#: Video previews show the frame at this offset (or the first one).
THUMBNAIL_VIDEO_SEEK_SECONDS = 1.0


class ThumbnailRenderer:
    """Render previews in the guest (ffmpeg) or, for images, in the backend."""

    def __init__(self, streams: GuestStreams) -> None:
        self.streams = streams

    async def render(self, claims: tokens.FileLinkClaims, version: str) -> bytes:
        """Return a small blurred JPEG of an image or video (cached)."""
        media = media_type(claims.path)
        if media.kind not in ("image", "video"):
            raise FileAccessError(404, "no_thumbnail", "No preview is available.")
        key = _thumbnail_cache_key(claims, version)
        cached = await cache.aget(key) if version else None
        if isinstance(cached, bytes):
            return cached
        seek = THUMBNAIL_VIDEO_SEEK_SECONDS if media.kind == "video" else None
        async with self.streams.transfer_slot(claims.workspace_id):
            stream, words, leftover = await self.streams.open_with_header(
                claims.workspace_id,
                guest_scripts.thumbnail_command(claims.path, THUMBNAIL_EDGE, seek),
            )
            try:
                if words[:2] == ["ERR", "no_ffmpeg"] and media.kind == "image":
                    data = None
                elif words and words[0] == "OK" and len(words) == 5:
                    data = await collect(
                        bounded_body(stream, leftover, int(words[1])),
                        THUMBNAIL_MAX_BYTES,
                    )
                    if not data.startswith(b"\xff\xd8"):
                        raise FileAccessError(
                            404, "no_thumbnail", "No preview is available."
                        )
                else:
                    raise guest_error(words)
            finally:
                await stream.aclose()
            if data is None:
                data = await self._decode_thumbnail(claims)
        if version:
            await cache.aset(key, data, THUMBNAIL_CACHE_SECONDS)
        return data

    async def _decode_thumbnail(self, claims: tokens.FileLinkClaims) -> bytes:
        """Render an image preview in the backend (guests without ffmpeg)."""
        stream, words, leftover = await self.streams.open_with_header(
            claims.workspace_id,
            guest_scripts.read_command(
                claims.path,
                first=None,
                last=None,
                suffix=None,
                maximum=THUMBNAIL_IMAGE_SOURCE_MAX_BYTES,
            ),
        )
        try:
            if not words or words[0] != "OK" or len(words) != 5:
                raise FileAccessError(404, "no_thumbnail", "No preview is available.")
            source = await collect(
                bounded_body(stream, leftover, int(words[1])),
                THUMBNAIL_IMAGE_SOURCE_MAX_BYTES,
            )
        finally:
            await stream.aclose()
        try:
            return await asyncio.to_thread(render_thumbnail, source)
        except Exception as exc:
            raise FileAccessError(
                404, "no_thumbnail", "No preview is available."
            ) from exc


def _thumbnail_cache_key(claims: tokens.FileLinkClaims, version: str) -> str:
    digest = hashlib.sha256(
        f"{claims.workspace_id}\0{claims.path}\0{version}".encode()
    ).hexdigest()
    return f"workspace-file-thumbnail:{digest}"


def render_thumbnail(source: bytes) -> bytes:
    """Return a blurred JPEG of at most :data:`THUMBNAIL_EDGE` pixels per side."""
    from PIL import Image, ImageFilter, ImageOps

    with Image.open(
        io.BytesIO(source), formats=("PNG", "JPEG", "GIF", "WEBP", "BMP")
    ) as image:
        if image.width * image.height > THUMBNAIL_IMAGE_MAX_PIXELS:
            raise ValueError("Image exceeds the preview pixel limit")
        image.draft("RGB", (THUMBNAIL_EDGE * 4, THUMBNAIL_EDGE * 4))
        picture = ImageOps.exif_transpose(image)
        picture.thumbnail((THUMBNAIL_EDGE, THUMBNAIL_EDGE), Image.Resampling.LANCZOS)
        picture = picture.convert("RGB").filter(ImageFilter.GaussianBlur(1.2))
    output = io.BytesIO()
    picture.save(output, format="JPEG", quality=60)
    return output.getvalue()
