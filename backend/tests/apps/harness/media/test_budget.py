"""Tests for the conversation-wide media budget and its metered loader."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from apps.harness.media import budget
from apps.harness.media.budget import (
    MediaAuthorizationError,
    MediaLimitError,
    MediaLoader,
    RequestPlan,
    checked_content,
)
from apps.harness.media.image_preview import prepare_image
from tests.apps.harness.support.fakes import TINY_PNG, MediaAccessor

_PDF = b"%PDF-1.4\nfixture"


def _image(payload: bytes = TINY_PNG) -> dict[str, Any]:
    data = base64.b64encode(payload).decode()
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": data},
    }


def _document(payload: bytes = _PDF) -> dict[str, Any]:
    data = base64.b64encode(payload).decode()
    return {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": data},
    }


def _planned(
    text: str, *, images_as_paths: bool = False, include_documents: bool = True
) -> RequestPlan:
    plan = RequestPlan(
        images_as_paths=images_as_paths, include_documents=include_documents
    )
    plan.add_user_text(text)
    return plan


def test_add_blocks_accounts_text_images_and_documents() -> None:
    plan = RequestPlan()
    image, document = _image(), _document()
    plan.add_blocks([{"type": "text", "text": "hé"}, image, document])
    assert plan.text_bytes == 3
    assert (plan.image_count, plan.media_count) == (1, 2)
    assert plan.image_bytes == len(TINY_PNG)
    assert plan.document_bytes == len(_PDF)
    assert plan.media_chars == len(image["source"]["data"]) + len(
        document["source"]["data"]
    )


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({"type": "image"}, "no valid source"),
        ({"type": "image", "source": {"media_type": "image/png"}}, "base64 source"),
        ({"type": "image", "source": {"data": "AAAA"}}, "base64 source"),
        ({"type": "audio", "source": {"media_type": "a", "data": "b"}}, "audio"),
        ({"source": {"media_type": "a", "data": "b"}}, "content block: unknown"),
        (
            {"type": "image", "source": {"media_type": "image/png", "data": "@"}},
            "invalid base64",
        ),
    ],
)
def test_add_blocks_refuses_malformed_blocks(
    block: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        RequestPlan().add_blocks([block])


def test_add_user_text_counts_references_per_path_and_kind() -> None:
    text = "![a](a.png) ![a](a.png) @file:/workspace/doc.pdf"
    plan = _planned(text)
    assert plan.text_bytes == len(text)
    assert plan.references == {
        ("/workspace/a.png", "image"): 2,
        ("/workspace/doc.pdf", "document"): 1,
    }
    assert _planned(text, images_as_paths=True).references == {
        ("/workspace/doc.pdf", "document"): 1
    }
    assert _planned(text, include_documents=False).references == {
        ("/workspace/a.png", "image"): 2
    }


def test_check_refuses_too_many_images_before_any_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget, "MAX_USER_IMAGE_BLOCKS", 2)
    plan = RequestPlan()
    plan.add_blocks([_image()])
    plan.add_user_text("![a](a.png)")
    plan.check()
    plan.add_user_text("@file:/workspace/b.png")
    with pytest.raises(MediaLimitError, match="too many image blocks"):
        plan.check()


def test_check_counts_documents_against_the_media_limit_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget, "MAX_USER_IMAGE_BLOCKS", 1)
    monkeypatch.setattr(budget, "MAX_USER_MEDIA_BLOCKS", 2)
    plan = _planned("![a](a.png) @file:/workspace/d.pdf")
    plan.check()
    plan.add_blocks([_document()])
    with pytest.raises(MediaLimitError, match="too many media blocks"):
        plan.check()


@pytest.mark.parametrize(
    ("name", "value", "blocks", "message"),
    [
        (
            "MAX_CLAUDE_IMAGE_BASE64_CHARS",
            -(-2 * len(TINY_PNG) // 3) - 1,
            [_image()],
            "aggregate image limit",
        ),
        (
            "MAX_CLAUDE_DOCUMENT_BYTES",
            2 * len(_PDF) - 1,
            [_document(), _document()],
            "aggregate PDF limit",
        ),
        ("MAX_USER_CONTENT_BYTES", 3, [{"type": "text", "text": "four"}], "content"),
    ],
)
def test_check_refuses_aggregate_limits(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: int,
    blocks: list[dict[str, Any]],
    message: str,
) -> None:
    plan = RequestPlan()
    plan.add_blocks(blocks)
    monkeypatch.setattr(budget, name, value + 1)
    plan.check()
    monkeypatch.setattr(budget, name, value)
    with pytest.raises(MediaLimitError, match=message):
        plan.check()


def test_content_limit_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "MAX_USER_CONTENT_BYTES", 1)
    plan = RequestPlan(enforce_content_limit=False)
    plan.add_text("long text")
    plan.check()


def test_checked_content_joins_text_only_requests_and_keeps_media() -> None:
    text = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
    assert checked_content(text) == "ab"
    mixed = [*text, _image()]
    assert checked_content(mixed) == mixed
    with pytest.raises(ValueError, match="no valid source"):
        checked_content([{"type": "image"}])


async def test_loader_reads_and_authorizes_each_path_once() -> None:
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    asked: list[str] = []

    async def authorize(path: str) -> bool:
        asked.append(path)
        return True

    loader = MediaLoader(accessor, _planned("![a](a.png) ![b](a.png)"), authorize)
    first = await loader.load("/workspace/a.png", "image")
    second = await loader.load("/workspace/a.png", "image")
    assert first == second
    assert first["source"]["media_type"] == "image/png"
    assert asked == ["/workspace/a.png"]
    assert [path for path, _size in accessor.no_follow_reads] == ["/workspace/a.png"]
    assert accessor.reads == accessor.no_follow_reads
    with pytest.raises(ValueError, match="after request preflight"):
        await loader.load("/workspace/a.png", "image")


async def test_loader_denied_authorization_never_reads_and_is_remembered() -> None:
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    calls = 0

    async def deny(_path: str) -> bool:
        nonlocal calls
        calls += 1
        return False

    loader = MediaLoader(accessor, _planned("![a](a.png) ![b](a.png)"), deny)
    for _ in range(2):
        with pytest.raises(MediaAuthorizationError, match=r"/workspace/a\.png"):
            await loader.load("/workspace/a.png", "image")
    assert calls == 1
    assert accessor.no_follow_reads == []


@pytest.mark.parametrize(
    "path", ["/workspace/../etc/a.png", "/srv/a.png", "/workspace/./a.png"]
)
async def test_loader_refuses_paths_outside_the_workspace(path: str) -> None:
    loader = MediaLoader(MediaAccessor(), RequestPlan(), None)
    with pytest.raises(ValueError, match="inside /workspace"):
        await loader.load(path, "image")


async def test_loader_refuses_references_missing_from_the_plan() -> None:
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    loader = MediaLoader(accessor, _planned("![a](a.png)"), None)
    with pytest.raises(ValueError, match="after request preflight"):
        await loader.load("/workspace/a.png", "document")
    assert accessor.no_follow_reads == []


async def test_loader_loads_pdfs_with_their_file_name_and_a_bounded_read() -> None:
    accessor = MediaAccessor({"/workspace/docs/r.pdf": _PDF})
    loader = MediaLoader(accessor, _planned("@file:/workspace/docs/r.pdf"), None)
    block = await loader.load("/workspace/docs/r.pdf", "document")
    assert block["type"] == "document"
    assert block["title"] == "r.pdf"
    ((_path, max_size),) = accessor.no_follow_reads
    assert max_size is not None
    assert (
        max_size
        == min(
            budget.MAX_CLAUDE_DOCUMENT_BYTES,
            (budget.MAX_USER_CONTENT_BYTES - len("@file:/workspace/docs/r.pdf"))
            * 3
            // 4,
        )
        + 1
    )
    assert loader.plan.references[("/workspace/docs/r.pdf", "document")] == 1


@pytest.mark.parametrize(
    ("path", "content", "kind", "message"),
    [
        ("/workspace/a.png", _PDF, "image", "media type: application/pdf"),
        ("/workspace/d.pdf", TINY_PNG, "document", "media type: image/png"),
    ],
)
async def test_loader_refuses_files_of_another_media_type(
    path: str, content: bytes, kind: str, message: str
) -> None:
    text = f"@file:{path}"
    loader = MediaLoader(MediaAccessor({path: content}), _planned(text), None)
    with pytest.raises(ValueError, match=message):
        await loader.load(path, kind)


async def test_loader_caches_failures_without_reading_again() -> None:
    accessor = MediaAccessor()
    loader = MediaLoader(accessor, _planned("![a](a.png) ![a](a.png)"), None)
    for _ in range(2):
        with pytest.raises(FileNotFoundError):
            await loader.load("/workspace/a.png", "image")
    assert len(accessor.no_follow_reads) == 1


async def test_loader_refuses_truncated_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget, "MAX_CLAUDE_DOCUMENT_BYTES", len(_PDF) - 1)
    accessor = MediaAccessor({"/workspace/d.pdf": _PDF})
    loader = MediaLoader(accessor, _planned("@file:/workspace/d.pdf"), None)
    with pytest.raises(MediaLimitError, match="document exceeds"):
        await loader.load("/workspace/d.pdf", "document")


async def test_loader_meters_repeated_documents_against_the_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget, "MAX_CLAUDE_DOCUMENT_BYTES", len(_PDF) * 2 - 1)
    accessor = MediaAccessor({"/workspace/d.pdf": _PDF})
    plan = _planned("@file:/workspace/d.pdf @file:/workspace/d.pdf")
    loader = MediaLoader(accessor, plan, None)
    with pytest.raises(MediaLimitError, match="document exceeds"):
        await loader.load("/workspace/d.pdf", "document")


async def test_loader_refuses_once_the_remaining_budget_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "@file:/workspace/d.pdf"
    monkeypatch.setattr(budget, "MAX_USER_CONTENT_BYTES", len(text))
    loader = MediaLoader(
        MediaAccessor({"/workspace/d.pdf": _PDF}), _planned(text), None
    )
    with pytest.raises(MediaLimitError, match="aggregate media limit"):
        await loader.load("/workspace/d.pdf", "document")


def test_skip_releases_only_planned_references() -> None:
    loader = MediaLoader(MediaAccessor(), _planned("![a](a.png)"), None)
    loader.skip("/workspace/a.png", "image")
    loader.skip("/workspace/a.png", "image")
    loader.skip("/workspace/b.png", "image")
    assert loader.plan.references[("/workspace/a.png", "image")] == 1


async def test_skipped_reference_cannot_be_loaded_afterwards() -> None:
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    loader = MediaLoader(accessor, _planned("![a](a.png)"), None)
    loader.skip("/workspace/a.png", "image")
    with pytest.raises(ValueError, match="after request preflight"):
        await loader.load("/workspace/a.png", "image")


async def test_loader_splits_the_image_aggregate_across_repeated_uses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview = await prepare_image(TINY_PNG)
    size = len(preview.content)
    monkeypatch.setattr(budget, "MAX_CLAUDE_IMAGE_BASE64_CHARS", 2 * size - 1)
    accessor = MediaAccessor({"/workspace/a.png": TINY_PNG})
    three = MediaLoader(accessor, _planned("![a](a.png) " * 3), None)
    with pytest.raises(MediaLimitError, match="remaining request budget"):
        await three.load("/workspace/a.png", "image")
    one = MediaLoader(accessor, _planned("![a](a.png)"), None)
    assert (await one.load("/workspace/a.png", "image"))["type"] == "image"
