"""User media references in the current and history messages (Claude blocks)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from apps.harness.media import context as media
from apps.harness.media.budget import MediaLimitError
from apps.harness.media.context import build_user_content
from apps.harness.media.limits import (
    MAX_CLAUDE_TOOL_ARGUMENT_BYTES,
    MAX_USER_CONTENT_BYTES,
    MAX_USER_MEDIA_BLOCKS,
)
from apps.harness.providers.base import LLMMessage
from tests.apps.harness.support.fakes import TINY_PNG, MediaAccessor


def _user(text: str) -> LLMMessage:
    return LLMMessage(role="user", content=text)


def _media_blocks(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return []
    return [block for block in content if block.get("type") in {"image", "document"}]


def _text(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") for block in content if block.get("type") == "text"
    )


def _inline_pdf(payload: bytes) -> dict[str, Any]:
    url = "data:application/pdf;base64," + base64.b64encode(payload).decode()
    return {
        "type": "file",
        "url": url,
        "mime": "application/pdf",
        "filename": "report.pdf",
    }


async def test_current_and_history_user_file_refs_load_png_and_pdf_in_place() -> None:
    png = TINY_PNG
    pdf = b"%PDF-1.7\nmedia"
    accessor = MediaAccessor({"/workspace/one.png": png, "/workspace/two.pdf": pdf})
    content = await build_user_content(
        _user("Before @file:/workspace/one.png after"),
        accessor=accessor,
        history=[LLMMessage(role="user", content="Prior @file:/workspace/two.pdf now")],
    )

    assert isinstance(content, list)
    media = _media_blocks(content)
    assert [(block["type"], block["source"]["media_type"]) for block in media] == [
        ("document", "application/pdf"),
        ("image", "image/png"),
    ]
    assert base64.b64decode(media[0]["source"]["data"]) == pdf
    assert base64.b64decode(media[1]["source"]["data"]) == png
    assert "Prior @file:/workspace/two.pdf now" in _text(content)
    assert "Before @file:/workspace/one.png after" in _text(content)
    assert [path for path, _ in accessor.reads] == [
        "/workspace/two.pdf",
        "/workspace/one.png",
    ]
    assert all(max_size is not None for _, max_size in accessor.no_follow_reads)
    assert len(accessor.no_follow_reads) == len(accessor.reads)


async def test_a_document_of_an_earlier_message_that_is_gone_is_only_named() -> None:
    """Otherwise no message would ever get through to such a chat again."""
    pdf = b"%PDF-1.7\nmedia"
    accessor = MediaAccessor({"/workspace/new.pdf": pdf, "/workspace/a.png": TINY_PNG})
    history = [
        _user("Prior @file:/workspace/gone.pdf and @file:/workspace/a.png"),
        LLMMessage(role="tool", tool_call_id="read-1", content=[_inline_pdf(pdf)]),
    ]
    content = await build_user_content(
        _user("Now @file:/workspace/new.pdf"), accessor=accessor, history=history
    )
    assert [block["type"] for block in _media_blocks(content)] == ["image", "document"]
    assert "Prior /workspace/gone.pdf and @file:" in _text(content)
    assert "[Document: report.pdf]" in _text(content)

    with pytest.raises(FileNotFoundError):
        await build_user_content(
            _user("Now @file:/workspace/gone.pdf"), accessor=accessor, history=history
        )


async def test_the_user_is_asked_once_per_message_for_a_file() -> None:
    """Also when a document that is gone has the content built again."""
    paths = [f"/workspace/{name}" for name in ("a.png", "refused.png", "gone.pdf")]
    accessor = MediaAccessor(dict.fromkeys(paths[:2], TINY_PNG))
    asked: list[str] = []

    async def authorize(path: str) -> bool:
        asked.append(path)
        return "refused" not in path

    for _message in range(2):
        asked.clear()
        content = await build_user_content(
            _user("Go on."),
            accessor=accessor,
            history=[_user(" ".join(f"@file:{path}" for path in paths))],
            authorize_read=authorize,
        )
        assert len(_media_blocks(content)) == 1
        assert asked == paths


async def test_more_documents_than_a_request_takes_are_only_named() -> None:
    pdf = b"%PDF-1.7\nmedia"
    paths = [f"/workspace/{number}.pdf" for number in range(MAX_USER_MEDIA_BLOCKS + 1)]
    accessor = MediaAccessor(dict.fromkeys(paths, pdf))
    content = await build_user_content(
        _user("Go on."),
        accessor=accessor,
        history=[_user(f"Read @file:{path}") for path in paths],
    )
    assert not _media_blocks(content)
    assert all(path in _text(content) for path in paths)
    assert accessor.reads == []

    with pytest.raises(MediaLimitError, match="too many media blocks"):
        await build_user_content(
            _user(" ".join(f"@file:{path}" for path in paths)), accessor=accessor
        )


async def test_user_media_requires_optional_authorization_before_read() -> None:
    accessor = MediaAccessor({"/workspace/screenshot.png": TINY_PNG})
    authorized: list[str] = []

    async def authorize(path: str) -> bool:
        authorized.append(path)
        return False

    content = await build_user_content(
        _user("Inspect @file:/workspace/screenshot.png"),
        accessor=accessor,
        authorize_read=authorize,
    )
    assert not _media_blocks(content)
    assert "/workspace/screenshot.png" in _text(content)
    assert authorized == ["/workspace/screenshot.png"]
    assert accessor.reads == []


async def test_user_media_rejects_traversal_and_nonmedia_refs_without_reads() -> None:
    accessor = MediaAccessor({"/workspace/photo.png": TINY_PNG})
    content = await build_user_content(
        _user(
            "@file:/workspace/../workspace/photo.png @file:/workspace/photo.png.bak "
            "@file:/tmp/outside.png @file:/workspace/photo.png"
        ),
        accessor=accessor,
    )
    assert len(accessor.reads) == 1
    assert "@file:/workspace/../workspace/photo.png" in _text(content)
    assert "@file:/workspace/photo.png.bak" in _text(content)
    assert "@file:/tmp/outside.png" in _text(content)
    assert len(_media_blocks(content)) == 1


async def test_repeated_media_is_read_once_and_count_limit_preflights() -> None:
    png = TINY_PNG
    accessor = MediaAccessor({"/workspace/a.png": png})
    authorized: list[str] = []

    async def authorize(path: str) -> bool:
        authorized.append(path)
        return True

    content = await build_user_content(
        _user(" ".join("@file:/workspace/a.png" for _ in range(3))),
        accessor=accessor,
        authorize_read=authorize,
    )
    assert len(_media_blocks(content)) == 3
    assert len(accessor.reads) == 1
    assert authorized == ["/workspace/a.png"]

    accessor = MediaAccessor({"/workspace/a.png": png})
    content = await build_user_content(
        _user(
            " ".join(
                "@file:/workspace/a.png" for _ in range(media.MAX_USER_IMAGE_BLOCKS + 1)
            )
        ),
        accessor=accessor,
    )
    assert not _media_blocks(content)
    assert "too many images" in _text(content)
    assert accessor.reads == []


async def test_oversized_explicit_media_keeps_path_without_partial_payload() -> None:
    limit = media.MAX_IMAGE_SOURCE_BYTES
    accessor = MediaAccessor(
        {"/workspace/too-large.png": b"\x89PNG\r\n\x1a\n" + b"x" * limit}
    )
    content = await build_user_content(
        _user("@file:/workspace/too-large.png"), accessor=accessor
    )
    assert not _media_blocks(content)
    assert "/workspace/too-large.png" in _text(content)
    assert len(accessor.reads) == 1
    assert accessor.reads[0][1] == limit


async def test_media_aggregate_limit_includes_inline_history_before_any_read() -> None:
    encoded = base64.b64encode(TINY_PNG).decode()
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    # Keep text within the request budget; the tiny PNG itself is well within the
    # request-wide byte cap. Multiple inline blocks below cross the max block cap
    # before any reference read, which proves preflight and mapping share counts.
    history = [
        LLMMessage(
            role="user",
            content=[
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                }
                for _ in range(media.MAX_USER_IMAGE_BLOCKS)
            ],
        )
    ]
    content = await build_user_content(
        _user("@file:/workspace/a.png"), accessor=accessor, history=history
    )
    assert not _media_blocks(content)
    assert "too many images" in _text(content)
    assert accessor.reads == []

    with pytest.raises(MediaLimitError, match="content exceeds"):
        await build_user_content(
            _user("x" * (MAX_USER_CONTENT_BYTES + 1)), accessor=accessor
        )
    assert accessor.reads == []


async def test_media_references_in_markdown_code_are_never_hydrated() -> None:
    accessor = MediaAccessor(
        {"/workspace/a.png": TINY_PNG, "/workspace/b.png": TINY_PNG}
    )
    prompt = (
        "`@file:/workspace/a.png`\n\n"
        "```text\n![x](/workspace/b.png) @file:/workspace/b.png\n```\n"
        "Show ![actual](/workspace/a.png)"
    )
    content = await build_user_content(_user(prompt), accessor=accessor)
    assert [block["type"] for block in _media_blocks(content)] == ["image"]
    assert accessor.reads == [("/workspace/a.png", accessor.reads[0][1])]
    rendered = _text(content)
    assert "`@file:/workspace/a.png`" in rendered
    assert "```text\n![x](/workspace/b.png) @file:/workspace/b.png\n```" in rendered


async def test_user_history_media_keeps_tool_calls() -> None:
    png = TINY_PNG
    accessor = MediaAccessor({"/workspace/private.png": png})
    user = LLMMessage(role="user", content="User ![photo](/workspace/private.png)")
    assistant = LLMMessage(
        role="assistant",
        content="Assistant text ![not read](/workspace/private.png)",
        tool_calls=[
            {
                "id": "call-123",
                "name": "read",
                "arguments": json.dumps(
                    {"path": "src/app.py", "token": "secret-token"}
                ),
            }
        ],
    )
    tool = LLMMessage(
        role="tool",
        tool_call_id="call-123",
        content=[{"type": "text", "text": "Tool output @file:/workspace/private.png"}],
    )
    content = await build_user_content(
        _user("Current"), accessor=accessor, history=[user, assistant, tool]
    )
    rendered = _text(content)
    assert len(accessor.reads) == 1
    assert len(_media_blocks(content)) == 1
    assert "Assistant text ![not read](/workspace/private.png)" in rendered
    assert "Tool output @file:/workspace/private.png" in rendered
    assert "Historical tool call: name=read id=call-123" in rendered
    assert '"path":"src/app.py"' in rendered
    assert '"token":"[redacted]"' in rendered
    assert "secret-token" not in rendered
    assert "Tool result id=call-123:" in rendered
    assert (
        rendered.index("User: User")
        < rendered.index("Assistant text")
        < rendered.index("Historical tool call: name=read")
        < rendered.index("Tool result id=call-123:")
        < rendered.index("Current user request:")
    )


async def test_history_tool_call_arguments_are_bounded_per_call() -> None:
    accessor = MediaAccessor()
    call = {
        "id": "call-long",
        "name": "write",
        "arguments": json.dumps(
            {"content": "x" * (MAX_CLAUDE_TOOL_ARGUMENT_BYTES + 100)}
        ),
    }
    content = await build_user_content(
        _user("continue"),
        accessor=accessor,
        history=[LLMMessage(role="assistant", tool_calls=[call])],
    )
    rendered = _text(content)
    assert "Historical tool call: name=write id=call-long" in rendered
    assert "[tool arguments truncated]" in rendered
    assert len(rendered.encode()) < MAX_CLAUDE_TOOL_ARGUMENT_BYTES + 500
