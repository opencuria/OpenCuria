"""Tests for workspace media references in user-authored text."""

from __future__ import annotations

import pytest

from apps.harness.media.references import (
    MediaReference,
    decode_markdown_link_path,
    label_file_references,
    media_references,
    parse_markdown_link_dest,
    resolve_workspace_image_path,
    workspace_media_path,
)


def test_resolve_workspace_image_path_relative_and_absolute() -> None:
    """Relative dests resolve under /workspace; remotes and escapes fail."""
    assert resolve_workspace_image_path("cat.png") == "/workspace/cat.png"
    assert resolve_workspace_image_path("./cat.png") == "/workspace/cat.png"
    assert (
        resolve_workspace_image_path("screenshots/login.png")
        == "/workspace/screenshots/login.png"
    )
    assert resolve_workspace_image_path("/workspace/cat.png") == "/workspace/cat.png"
    assert resolve_workspace_image_path('cat.png "kitten"') == "/workspace/cat.png"
    assert resolve_workspace_image_path("https://example.com/a.png") is None
    assert resolve_workspace_image_path("../etc/passwd.png") is None
    assert resolve_workspace_image_path("/srv/x.png") is None
    assert resolve_workspace_image_path("notes.txt") is None
    assert resolve_workspace_image_path("/workspace/clip.mp4") is None


def test_resolve_workspace_image_path_decodes_percent_escapes_once() -> None:
    """Dests are URLs: ``%20`` names a space, and escapes cannot leave."""
    expected = "/workspace/shots/my shot.png"
    assert resolve_workspace_image_path("/workspace/shots/my%20shot.png") == expected
    assert resolve_workspace_image_path("<shots/my shot.png>") == expected
    assert resolve_workspace_image_path("shots/my%20shot.png?v=2") == expected
    assert (
        resolve_workspace_image_path("100%25%20done%231.png")
        == "/workspace/100% done#1.png"
    )
    assert resolve_workspace_image_path("a%252e.png") == "/workspace/a%2e.png"
    assert resolve_workspace_image_path("%2e%2e/etc/passwd.png") is None
    assert resolve_workspace_image_path("%2Ftmp/x.png") is None
    assert resolve_workspace_image_path("bad%ZZ.png") is None
    assert resolve_workspace_image_path("bad%00.png") is None


@pytest.mark.parametrize(
    "dest",
    ["", "   ", "//cdn.test/a.png", "data:image/png;base64,AAAA", "javascript%3Ax.png"],
)
def test_resolve_workspace_image_path_refuses_empty_and_scheme_dests(dest: str) -> None:
    assert resolve_workspace_image_path(dest) is None


def test_resolve_workspace_image_path_accepts_upper_case_image_extensions() -> None:
    assert resolve_workspace_image_path("Shot.JPEG") == "/workspace/Shot.JPEG"
    assert resolve_workspace_image_path("/workspace") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  a.png  ", "a.png"),
        ("<a b.png> 'title'", "a b.png"),
        ("<a.png", "a.png"),
        ("a.png (caption)", "a.png"),
        ('a.png\t"t"', "a.png"),
        ("", ""),
    ],
)
def test_parse_markdown_link_dest_strips_wrapping_and_titles(
    raw: str, expected: str
) -> None:
    assert parse_markdown_link_dest(raw) == expected


@pytest.mark.parametrize(
    ("dest", "expected"),
    [
        ("a%20b.png#frag", "a b.png"),
        ("?only-query", None),
        ("%C3%A4.png", "ä.png"),
        ("%FF.png", None),
        ("tab%09.png", None),
        ("back%5Cslash.png", None),
        ("trail%2", None),
    ],
)
def test_decode_markdown_link_path_decodes_once_and_refuses_unsafe_text(
    dest: str, expected: str | None
) -> None:
    assert decode_markdown_link_path(dest) == expected


def test_label_file_references_shows_only_file_names() -> None:
    assert (
        label_file_references("see @file:/workspace/a/b/report.pdf now")
        == "see report.pdf now"
    )
    assert label_file_references("mail@file:/workspace/x.png") == (
        "mail@file:/workspace/x.png"
    )
    assert label_file_references("@file:/etc/passwd") == "@file:/etc/passwd"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/workspace/a.png", "/workspace/a.png"),
        ("/workspace/./a.png", None),
        ("/workspace/../etc/a.png", None),
        ("/workspace//a.png", None),
        ("/srv/a.png", None),
        ("workspace/a.png", None),
        ("/workspace/a\nb.png", None),
    ],
)
def test_workspace_media_path_accepts_only_normalized_workspace_paths(
    path: str, expected: str | None
) -> None:
    assert workspace_media_path(path) == expected


def test_media_references_find_markdown_images_and_file_mentions_in_order() -> None:
    text = "![a](shot.png) then @file:/workspace/doc.pdf, and @file:/workspace/b.webp"
    found = media_references(text)
    assert found == [
        MediaReference(0, 14, "/workspace/shot.png", "image", markdown=True),
        MediaReference(20, 44, "/workspace/doc.pdf", "document", markdown=False),
        MediaReference(50, len(text), "/workspace/b.webp", "image", markdown=False),
    ]
    assert text[found[1].start : found[1].end] == "@file:/workspace/doc.pdf"


def test_media_references_ignore_code_spans_and_fences() -> None:
    text = (
        "`![x](inline.png)` and ``@file:/workspace/tick.png``\n"
        "```md\n![y](fenced.png)\n@file:/workspace/fenced.pdf\n```\n"
        "~~~~\n![z](tilde.png)\n~~~~\n"
        "![ok](visible.png)"
    )
    assert [ref.path for ref in media_references(text)] == ["/workspace/visible.png"]


def test_media_references_keep_text_after_an_unclosed_backtick() -> None:
    text = "a ` b ![x](seen.png)"
    assert [ref.path for ref in media_references(text)] == ["/workspace/seen.png"]


@pytest.mark.parametrize(
    "text",
    [
        "![x](https://example.com/a.png)",
        "![x](../outside.png)",
        "![x](sub/../../outside.png)",
        "![x](notes.txt)",
        "@file:/workspace/notes.txt",
        "@file:/workspace/a.png.bak",
        "@file:/workspace/../etc/a.png",
        "user@file:/workspace/a.png",
    ],
)
def test_media_references_skip_unsafe_or_unsupported_targets(text: str) -> None:
    assert media_references(text) == []


def test_media_references_trim_trailing_punctuation_of_file_mentions() -> None:
    found = media_references("(@file:/workspace/a.png), done")
    assert [(ref.path, ref.kind) for ref in found] == [("/workspace/a.png", "image")]


def test_media_references_prefer_markdown_when_spans_overlap() -> None:
    text = "![@file:/workspace/x.png](/workspace/y.png)"
    assert media_references(text) == [
        MediaReference(0, len(text), "/workspace/y.png", "image", markdown=True)
    ]
