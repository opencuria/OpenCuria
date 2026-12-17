"""Plugin icons: sanitized SVG, re-encoded PNG and the fallback chain."""

from __future__ import annotations

import io
from collections.abc import Callable

import pytest
from PIL import Image

from apps.plugins.models import PluginIcon
from apps.plugins.services import icons
from apps.plugins.services.egress import EgressResponse, PublicFetchError
from apps.plugins.services.icons import (
    PNG,
    SVG,
    IconData,
    IconError,
    icon_from_bytes,
    icon_url,
    normalize_raster,
    resolve_icon,
    sanitize_svg,
    simple_icons_slug,
    store_icon,
    stored_icon,
)
from apps.plugins.services.registry_servers import parse_server

SAFE = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    b'<title>Acme</title><path d="M0 0h24v24H0z" fill="#123456"/></svg>'
)


def png(size: tuple[int, int] = (512, 300), image_format: str = "PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGBA" if image_format == "PNG" else "RGB", size, "red").save(
        out, format=image_format
    )
    return out.getvalue()


def test_safe_svg_keeps_its_drawing():
    cleaned = sanitize_svg(SAFE)
    assert cleaned.startswith(b"<svg")
    assert b'd="M0 0h24v24H0z"' in cleaned
    assert b'fill="#123456"' in cleaned
    assert sanitize_svg(cleaned) == cleaned


def test_scripts_handlers_foreign_content_and_external_references_go():
    hostile = (
        b'<svg xmlns="http://www.w3.org/2000/svg" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" onload="alert(1)">'
        b"<script>alert(1)</script>"
        b"<style>@import url(https://evil.test/x.css);</style>"
        b'<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div>'
        b"</foreignObject>"
        b'<image href="https://evil.test/track.png"/>'
        b'<a href="javascript:alert(1)"><path d="M1 1"/></a>'
        b'<path d="M0 0" onclick="x()" fill="url(https://evil.test/#p)" '
        b'style="fill:url(#ok)" data-x="1"/>'
        b'<use xlink:href="https://evil.test/sprite.svg#a"/>'
        b'<use xlink:href="#local"/>'
        b'<rect style="background:url(https://evil.test/x)" width="1" height="1"/>'
        b"</svg>"
    )

    cleaned = sanitize_svg(hostile).decode()

    for gone in (
        "script",
        "onload",
        "onclick",
        "@import",
        "foreignObject",
        "image",
        "javascript",
        "evil.test",
        "data-x",
        "<a",
    ):
        assert gone not in cleaned
    assert 'style="fill:url(#ok)"' in cleaned
    assert 'href="#local"' in cleaned


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (
            (
                b'<!DOCTYPE svg [<!ENTITY x "y">]>'
                b'<svg xmlns="http://www.w3.org/2000/svg"><path/></svg>'
            ),
            "DOCTYPE",
        ),
        (b"<svg", "well-formed"),
        (b'<html xmlns="http://www.w3.org/1999/xhtml"/>', "not an SVG"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', "draws nothing"),
        (b"<svg>" + b" " * (icons.MAX_ICON_BYTES + 1), "too large"),
    ],
)
def test_unusable_svgs_are_refused(data, message):
    with pytest.raises(IconError, match=message):
        sanitize_svg(data)


def test_large_svgs_are_refused_after_cleaning():
    path = b'<path d="M0 0"/>' * 9000
    with pytest.raises(IconError, match="too large"):
        sanitize_svg(b'<svg xmlns="http://www.w3.org/2000/svg">' + path + b"</svg>")


def test_raster_icons_become_small_pngs():
    data = normalize_raster(png())
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert max(image.size) == icons.RASTER_EDGE
    assert icon_from_bytes(
        png((16, 16), "JPEG"), "image/jpeg", source="x"
    ).content_type == (PNG)


@pytest.mark.parametrize(
    "data",
    [
        b"not an image",
        png(image_format="BMP"),
        png((5000, 5000)),
        b"\x89PNG\r\n\x1a\n" + b"0" * 64,
        b"x" * (icons.MAX_ICON_BYTES + 1),
    ],
)
def test_unusable_raster_data_is_refused(data):
    with pytest.raises(IconError):
        normalize_raster(data)


def test_svg_is_detected_by_type_or_content():
    assert icon_from_bytes(SAFE, "text/plain", source="x").content_type == SVG
    assert icon_from_bytes(
        b"<?xml version='1.0'?>" + SAFE, "", source="x"
    ).extension == ("svg")
    icon = IconData(PNG, b"data", "registry")
    assert (icon.extension, len(icon.sha256)) == ("png", 64)
    assert icon_url(icon.sha256) == f"/plugins/icons/{icon.sha256}/"


@pytest.mark.parametrize(
    ("title", "slug"),
    [("GitHub", "github"), ("Google+", "googleplus"), ("A.B c", "abc")],
)
def test_simple_icons_slugs(title, slug):
    assert simple_icons_slug(title) == slug


def fetcher(
    pages: dict[str, EgressResponse],
) -> tuple[Callable[[str], EgressResponse], list[str]]:
    asked: list[str] = []

    def fetch(url: str) -> EgressResponse:
        asked.append(url)
        if url not in pages:
            raise PublicFetchError("unreachable")
        return pages[url]

    return fetch, asked


def ok(url: str, body: bytes, content_type: str) -> EgressResponse:
    return EgressResponse(200, url, body, {"content-type": content_type})


def test_registry_icons_come_first_light_svg_before_raster():
    server = parse_server(
        {
            "name": "app.acme/acme",
            "version": "1",
            "title": "Acme",
            "icons": [
                {"src": "https://acme.test/dark.svg", "mimeType": SVG, "theme": "dark"},
                {
                    "src": "https://acme.test/icon.png",
                    "mimeType": PNG,
                    "sizes": ["256x256"],
                },
                {
                    "src": "https://acme.test/icon.svg",
                    "mimeType": SVG,
                    "sizes": ["any"],
                },
            ],
        }
    )
    fetch, asked = fetcher(
        {
            "https://acme.test/icon.svg": ok(
                "https://acme.test/icon.svg", b"broken", SVG
            ),
            "https://acme.test/icon.png": ok("https://acme.test/icon.png", png(), PNG),
        }
    )

    found = resolve_icon(server, fetch=fetch)

    assert found is not None
    assert (found.content_type, found.source) == (PNG, "registry")
    assert asked == ["https://acme.test/icon.svg", "https://acme.test/icon.png"]


def test_simple_icons_follow_then_the_website():
    server = parse_server(
        {"name": "com.acme/mcp", "version": "1", "websiteUrl": "https://www.acme.test/"}
    )
    color, mono = (template.format(slug="acme") for template in icons.SIMPLE_ICONS_URLS)
    fetch, asked = fetcher({mono: ok(mono, SAFE, SVG)})

    found = resolve_icon(server, fetch=fetch)

    assert found is not None
    assert found.source == "simple-icons:acme"
    assert asked == [color, mono]

    site = (
        b'<html><head><link rel="icon" href="/small.png" sizes="16x16">'
        b'<link rel="apple-touch-icon" href="/touch.png" sizes="180x180">'
        b'<link rel="stylesheet" href="/x.css"><link rel="icon">'
        b'<link rel="icon" href="http://insecure.test/i.png"></head></html>'
    )
    fetch, asked = fetcher(
        {
            "https://www.acme.test/": ok("https://www.acme.test/", site, "text/html"),
            "https://www.acme.test/touch.png": EgressResponse(404, "x"),
            "https://www.acme.test/small.png": ok("x", png((16, 16)), PNG),
        }
    )
    found = resolve_icon(server, simple_icon="none-here", fetch=fetch)
    assert found is not None
    assert found.source == "website"
    assert asked[-2:] == [
        "https://www.acme.test/touch.png",
        "https://www.acme.test/small.png",
    ]


def test_the_namespace_domain_stands_in_for_a_missing_website():
    server = parse_server({"name": "com.acme/mcp", "version": "1"})
    fetch, asked = fetcher(
        {"https://acme.com/favicon.ico": ok("x", png((32, 32), "ICO"), "image/x-icon")}
    )

    found = resolve_icon(server, fetch=fetch)

    assert found is not None
    assert "https://acme.com" in asked
    assert asked[-2:] == [
        "https://acme.com/apple-touch-icon.png",
        "https://acme.com/favicon.ico",
    ]


def test_without_any_icon_clients_draw_a_letter():
    server = parse_server({"name": "io.github.acme/tools", "version": "1"})
    fetch, _ = fetcher({})
    assert resolve_icon(server, fetch=fetch) is None


@pytest.mark.django_db
def test_icons_are_stored_once_per_content():
    icon = icon_from_bytes(SAFE, SVG, source="test")
    first, second = store_icon(icon), store_icon(icon)

    assert first.id == second.id
    assert PluginIcon.objects.filter(sha256=icon.sha256).count() == 1
    assert stored_icon(icon.sha256.upper()) == first
    assert stored_icon("0" * 64) is None
