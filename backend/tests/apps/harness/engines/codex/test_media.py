"""Tests for Codex media conversion: PDF text extraction, images and attachments."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.file_types import FileContent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex import media
from apps.harness.engines.codex.media import image_attachments
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.providers.base import LLMMessage
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.codex.codex_fixtures import (
    auth,
    codex_engine,
)
from tests.apps.harness.engines.shared.pdf_fixtures import pdf_bytes
from tests.apps.harness.support.fakes import TINY_PNG, MediaAccessor


def file_part(payload: bytes) -> dict[str, Any]:
    """Build the canonical inline PDF part used by attachments and user history."""
    return {
        "type": "file",
        "mime": "application/pdf",
        "filename": "local.pdf",
        "url": "data:application/pdf;base64," + base64.b64encode(payload).decode(),
    }


async def test_pdf_text_and_dynamic_tool_conversion() -> None:
    """Real PDF text is supported and truthfully labelled as text-only."""
    result = await media.dynamic_content([file_part(pdf_bytes())])
    assert result[0]["type"] == "inputText"
    assert "Hello PDF" in result[0]["text"]
    assert "images and layout are not preserved" in result[0]["text"]
    block = media.data_url_block(file_part(pdf_bytes())["url"])
    assert (await media.convert([block]))[0]["type"] == "text"


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (b"%PDF-invalid", "malformed"),
        (pdf_bytes(encrypted=True), "Encrypted"),
        (pdf_bytes(text=""), "no extractable text"),
        (pdf_bytes(pages=101), "100-page"),
        (pdf_bytes(text="A" * (512 * 1024 + 1)), "512 KiB"),
    ],
    ids=["malformed", "encrypted", "image-only", "page-limit", "text-limit"],
)
async def test_pdf_rejects_invalid_encrypted_empty_and_oversized(
    payload: bytes,
    match: str,
) -> None:
    """Unsupported documents fail visibly instead of yielding silent empty content."""
    with pytest.raises(ValueError, match=match):
        await media.dynamic_content([file_part(payload)])


async def test_pdf_never_opens_arbitrary_file_uri() -> None:
    """Only checked inline content or authorized no-follow media is accepted."""
    part = file_part(b"unused")
    part["url"] = "file:///etc/passwd"
    with pytest.raises(ValueError, match="data URL"):
        await media.dynamic_content([part])
    part = file_part(b"%PDF-" + b"x" * (20 * 1024 * 1024))
    with pytest.raises(ValueError, match="input limit"):
        await media.dynamic_content([part])


@pytest.mark.parametrize("cancel", [False, True])
async def test_pdf_timeout_and_cancellation_reap_parser(
    tmp_path,
    monkeypatch,
    cancel: bool,
) -> None:
    """Cancellation and wall timeouts kill and reap a parser, not a lingering thread."""
    worker = tmp_path / "slow_worker.py"
    worker.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(media, "_PDF_WORKER", worker)
    monkeypatch.setattr(media, "PDF_TIMEOUT", 0.1 if not cancel else 10)
    original = asyncio.create_subprocess_exec
    created = asyncio.Event()
    children = []

    async def start(*args, **kwargs):
        process = await original(*args, **kwargs)
        children.append(process)
        created.set()
        return process

    monkeypatch.setattr(media.asyncio, "create_subprocess_exec", start)
    task = asyncio.create_task(media.dynamic_content([file_part(pdf_bytes())]))
    await created.wait()
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else ValueError):
        await task
    assert children[0].returncode is not None


async def test_pdf_workspace_read_is_authorized_and_no_follow() -> None:
    """Codex PDF references use the same checked workspace loader as images."""
    from tests.apps.harness.support.fakes import MediaAccessor

    class NoFollowOnly(MediaAccessor):
        """Any accidental ordinary read fails this test."""

        @override
        async def read_file_no_follow(
            self, path: str, max_size: int | None = None
        ) -> FileContent:
            return await super().read_file(path, max_size)

        @override
        async def read_file(
            self, path: str, max_size: int | None = None
        ) -> FileContent:
            raise AssertionError("ordinary read must not be used")

    accessor = NoFollowOnly({"/workspace/local.pdf": pdf_bytes()})
    authorized = []

    async def authorize(path: str) -> bool:
        authorized.append(path)
        return True

    content = await media.user_input(
        "Read @file:/workspace/local.pdf",
        accessor=accessor,
        opts=RunOptions(authorize_file_read=authorize),
        include_history=False,
    )
    assert authorized == ["/workspace/local.pdf"]
    assert len(accessor.reads) == 1
    assert "Hello PDF" in str(content)


@pytest.mark.parametrize(
    ("documents", "named"),
    [
        ([pdf_bytes(text="")], True),
        ([pdf_bytes(text="A" * 400_000)] * 2, True),
        ([pdf_bytes(text="A" * 400_000)], False),
    ],
    ids=["image-only", "too-long", "fits"],
)
async def test_documents_of_the_chat_never_keep_a_new_thread_from_starting(
    documents: list[bytes], named: bool
) -> None:
    """What the chat was told once may not be readable now, or be too much at once."""
    files = {f"/workspace/{n}.pdf": payload for n, payload in enumerate(documents)}
    history = [LLMMessage(role="user", content=f"Read @file:{path}") for path in files]
    content = await media.user_input(
        "Go on.",
        accessor=MediaAccessor(files),
        opts=RunOptions(history=history),
        include_history=True,
    )
    text = "".join(part["text"] for part in content)
    assert ("PDF extracted text only" in text) is not named
    assert all(path in text for path in files)
    assert len(text) < 600_000


async def test_the_user_is_asked_once_for_a_file_of_the_chat() -> None:
    """The document has no text, so the chat is told again without it."""
    files = {"/workspace/a.png": TINY_PNG, "/workspace/b.pdf": pdf_bytes(text="")}
    asked: list[str] = []

    async def authorize(path: str) -> bool:
        asked.append(path)
        return True

    history = [LLMMessage(role="user", content=f"See @file:{path}") for path in files]
    content = await media.user_input(
        "Go on.",
        accessor=MediaAccessor(files),
        opts=RunOptions(history=history, authorize_file_read=authorize),
        include_history=True,
    )
    assert sum(part["type"] == "image" for part in content) == 1
    assert asked == list(files)


async def test_a_document_of_the_message_itself_must_be_readable() -> None:
    history = [LLMMessage(role="user", content="Read @file:/workspace/0.pdf")]
    accessor = MediaAccessor({"/workspace/1.pdf": pdf_bytes(text="")})
    with pytest.raises(ValueError, match="no extractable text"):
        await media.user_input(
            "Read @file:/workspace/1.pdf",
            accessor=accessor,
            opts=RunOptions(history=history),
            include_history=True,
        )


async def test_tool_images_use_checked_inline_dynamic_content():
    from apps.harness.engines.codex.media import dynamic_content
    from tests.apps.harness.support.fakes import TINY_PNG

    encoded = base64.b64encode(TINY_PNG).decode()
    result = await dynamic_content(
        [
            {"type": "text", "text": "Screenshot captured"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64," + encoded},
            },
        ]
    )
    assert result[0] == {"type": "inputText", "text": "Screenshot captured"}
    assert result[1] == {
        "type": "inputImage",
        "imageUrl": "data:image/png;base64," + encoded,
    }
    with pytest.raises(ValueError, match="valid base64 data URL"):
        await dynamic_content(
            [{"type": "image_url", "image_url": {"url": "https://example.test/image"}}]
        )


async def test_inline_generated_image_is_bounded_and_not_a_remote_url():
    engine = codex_engine(default_tool_registry(), session=CodexSession(auth=auth()))
    encoded = base64.b64encode(TINY_PNG).decode()
    result = await image_attachments(
        {"type": "imageGeneration", "result": encoded},
        accessor=engine.accessor,
        authorize_read=engine._authorize_read,
    )
    assert result[0]["url"] == "data:image/png;base64," + encoded
    for value in ("https://example.com/image.png", "invalid base64", "x" * 8000001):
        assert (
            await image_attachments(
                {"type": "imageGeneration", "result": value},
                accessor=engine.accessor,
                authorize_read=engine._authorize_read,
            )
            == []
        )


def _png_url() -> str:
    return "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()


async def test_text_and_images_convert_for_turns_and_tool_results() -> None:
    blocks = [
        {"type": "text", "text": "look"},
        media.data_url_block(_png_url()),
    ]
    assert await media.convert(blocks) == [
        {"type": "text", "text": "look"},
        {"type": "image", "url": _png_url()},
    ]
    assert await media.convert(blocks, dynamic=True) == [
        {"type": "inputText", "text": "look"},
        {"type": "inputImage", "imageUrl": _png_url()},
    ]


async def test_unknown_blocks_and_oversized_requests_are_refused(monkeypatch) -> None:
    with pytest.raises(ValueError, match="Unsupported Codex content block"):
        await media.convert([{"type": "audio"}])
    monkeypatch.setattr(media, "MAX_USER_CONTENT_BYTES", 8)
    assert await media.convert([{"type": "text", "text": "x" * 8}])
    with pytest.raises(ValueError, match="exceeds the input limit"):
        await media.convert([{"type": "text", "text": "x" * 5}] * 2)


@pytest.mark.parametrize(
    ("script", "match"),
    [
        ('print(\'{"error": "Worker said no"}\')', "Worker said no"),
        ("print('{\"text\": 5}')", "text limit"),
        ("import sys; sys.exit(3)", "resource limits or failed"),
        ("print('x' * 2000)", "output limit"),
        ("import json; print(json.dumps({'text': 'y' * 20}))", "text limit"),
    ],
)
async def test_worker_answers_are_bounded_and_checked(
    tmp_path, monkeypatch, script, match
) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(script + "\n")
    monkeypatch.setattr(media, "_PDF_WORKER", worker)
    monkeypatch.setattr(media, "MAX_PDF_TEXT_BYTES", 10)
    with pytest.raises(ValueError, match=match):
        await media.dynamic_content([file_part(pdf_bytes())])


async def _never_asked(path: str) -> bool:
    raise AssertionError(f"authorization asked for {path}")


async def test_only_image_items_carry_attachments() -> None:
    item = {"type": "commandExecution", "result": base64.b64encode(TINY_PNG).decode()}
    assert (
        await image_attachments(item, accessor=None, authorize_read=_never_asked) == []
    )
    pdf = "data:application/pdf;base64," + base64.b64encode(pdf_bytes()).decode()
    item = {"type": "imageGeneration", "result": pdf}
    assert (
        await image_attachments(item, accessor=None, authorize_read=_never_asked) == []
    )
    item = {"type": "imageView", "path": "/workspace/a.png"}
    assert (
        await image_attachments(item, accessor=None, authorize_read=_never_asked) == []
    )


async def _allow(path: str) -> bool:
    return True


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("/workspace/notes.txt", TINY_PNG),
        ("/workspace/huge.png", TINY_PNG + b"x" * 6_000_001),
        ("/workspace/missing.png", None),
    ],
    ids=["not-an-image-type", "too-large", "unreadable"],
)
async def test_workspace_previews_need_a_small_readable_image(path, content) -> None:
    files = {} if content is None else {path: content}
    accessor = MediaAccessor(files)
    item = {"type": "imageView", "path": path}
    assert await image_attachments(item, accessor=accessor, authorize_read=_allow) == []
    viewed = await image_attachments(
        {"type": "imageView", "path": "/workspace/shot.png"},
        accessor=MediaAccessor({"/workspace/shot.png": TINY_PNG}),
        authorize_read=_allow,
    )
    assert viewed == [
        {
            "type": "file",
            "mime": "image/png",
            "filename": "shot.png",
            "url": _png_url(),
        }
    ]


async def test_previews_never_trust_an_unflagged_oversized_read() -> None:
    """A runner answer larger than requested is refused even without truncation."""

    class Oversharing(MediaAccessor):
        @override
        async def read_file_no_follow(
            self, path: str, max_size: int | None = None
        ) -> FileContent:
            content = self.files[path]
            return FileContent(content=content, size=len(content))

    accessor = Oversharing({"/workspace/big.png": TINY_PNG + b"x" * 6_000_001})
    item = {"type": "imageView", "path": "/workspace/big.png"}
    assert await image_attachments(item, accessor=accessor, authorize_read=_allow) == []
