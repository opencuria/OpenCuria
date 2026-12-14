"""What the preview ingress enforces: cookies, paths, headers and the bridge."""

from __future__ import annotations

import pytest

from apps.previews import policy
from apps.runners.domain.previews import parse_preview_settings

ONE_DOMAIN = parse_preview_settings("https://oc.test", "oc.test", "")
USERCONTENT = parse_preview_settings("https://oc.test", "usercontent.test", "")
PORTS = parse_preview_settings("http://10.0.0.5", "", "8100-8199")
LOCAL = parse_preview_settings("http://oc.test:5173", "oc.test:8000", "")


@pytest.mark.parametrize(
    ("config", "port", "name", "attributes"),
    [
        (ONE_DOMAIN, None, "__Host-opencuria_preview", ["SameSite=Lax", "Secure"]),
        (
            USERCONTENT,
            None,
            "__Host-opencuria_preview",
            ["SameSite=None", "Partitioned", "Secure"],
        ),
        # Cookies ignore ports: every preview port names its own cookie.
        (PORTS, 8101, "opencuria_preview_8101", ["SameSite=Lax"]),
        (LOCAL, None, "opencuria_preview", ["SameSite=Lax"]),
    ],
)
def test_login_cookies_are_host_only_and_fit_their_mode(config, port, name, attributes):
    assert policy.cookie_name(config, port) == name
    header = policy.cookie_header(config, name, "v", 60)
    parts = header.split("; ")
    assert parts[:4] == [f"{name}=v", "Path=/", "Max-Age=60", "HttpOnly"]
    assert parts[4:] == attributes
    assert "Domain" not in header


def test_opencuria_cookies_never_reach_the_app():
    value = (
        b"theme=dark; opencuria_preview_8101=x; __Host-opencuria_preview=y; "
        b"desktop_auth=z; sessionid=s; csrftoken=c; mcp_oauth_ab12=o; app=1"
    )
    # On the web app's own host every OpenCuria cookie goes.
    assert policy.strip_cookies(value, PORTS) == b"theme=dark; app=1"
    assert policy.strip_cookies(b"desktop_auth=z", PORTS) is None
    # Elsewhere only preview logins are OpenCuria's: a Django app in the
    # workspace keeps its own session and CSRF cookies.
    assert policy.strip_cookies(value, ONE_DOMAIN) == (
        b"theme=dark; desktop_auth=z; sessionid=s; csrftoken=c; mcp_oauth_ab12=o; app=1"
    )
    headers = [(b"cookie", b"a=1; opencuria_preview=v")]
    assert policy.read_cookie(headers, "opencuria_preview") == "v"
    assert policy.read_cookie(headers, "missing") is None
    assert policy.read_cookie([(b"cookie", b'bad="')], "bad") is None


@pytest.mark.parametrize(
    ("site", "mode", "foreign"),
    [
        (b"same-origin", b"cors", False),
        (b"none", b"navigate", False),
        (b"cross-site", b"navigate", False),
        (b"same-site", b"no-cors", True),
        (b"cross-site", b"cors", True),
        (None, None, False),
    ],
)
def test_other_sites_may_navigate_to_previews_but_load_nothing(site, mode, foreign):
    headers = [
        (name, value)
        for name, value in ((b"sec-fetch-site", site), (b"sec-fetch-mode", mode))
        if value is not None
    ]
    assert policy.foreign_fetch(headers) is foreign


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", "/"),
        ("/todos?filter=open#top", "/todos?filter=open#top"),
        ("//evil.example/x", "/"),
        ("/\\evil.example", "/"),
        ("https://evil.example", "/"),
        ("todos", "/"),
        ("/a\r\nSet-Cookie: x", "/"),
        ("/" + "a" * 3000, "/"),
    ],
)
def test_return_paths_stay_on_the_preview(path, expected):
    assert policy.safe_path(path) == expected


def test_login_goes_through_the_web_app_with_the_path(settings):
    settings.PUBLIC_URL = "https://oc.test"
    assert policy.login_url("k3x7", "/a b?x=1") == (
        "https://oc.test/preview/k3x7?path=%2Fa%20b%3Fx%3D1"
    )
    assert policy.login_url("k3x7", "//evil") == "https://oc.test/preview/k3x7?path=%2F"


def test_apps_cannot_set_opencuria_cookies_on_the_shared_host():
    toss = [(b"set-cookie", b"sessionid=forged; Path=/"), (b"set-cookie", b"own=1")]
    kept = policy.response_headers(toss, "http://10.0.0.5", PORTS)
    assert [value for name, value in kept if name == b"set-cookie"] == [b"own=1"]
    other = policy.response_headers(toss, "https://oc.test", ONE_DOMAIN)
    assert (b"set-cookie", b"sessionid=forged; Path=/") in other


def test_enforced_headers_replace_what_the_app_sends():
    out = policy.response_headers(
        [
            (b"content-type", b"text/html"),
            (b"x-frame-options", b"DENY"),
            (b"x-robots-tag", b"all"),
            (b"referrer-policy", b"unsafe-url"),
            (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'"),
            (b"content-security-policy-report-only", b"frame-ancestors 'none'"),
            (b"set-cookie", b"opencuria_preview=forged; Path=/"),
            (b"set-cookie", b"app=1; Path=/"),
        ],
        "https://oc.test",
        ONE_DOMAIN,
    )
    assert out == [
        (b"content-type", b"text/html"),
        (b"content-security-policy", b"default-src 'self'"),
        (b"set-cookie", b"app=1; Path=/"),
        (b"x-robots-tag", b"noindex, nofollow, noarchive, nosnippet"),
        (b"referrer-policy", b"no-referrer"),
        (b"content-security-policy", b"frame-ancestors 'self' https://oc.test"),
    ]


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (b"<!doctype html><html><head><title>t</title>", b"<head>{tag}<title>"),
        (b"<HTML lang=en><body>x", b"<HTML lang=en>{tag}<body>"),
        (b"<!DOCTYPE html><p>x", b"<!DOCTYPE html>{tag}<p>"),
        (b"plain", b"{tag}plain"),
    ],
)
def test_the_bridge_goes_into_the_head(page, expected):
    tag = policy.bridge_tag(5173)
    assert b'data-port="5173"' in tag
    assert expected.replace(b"{tag}", tag) in policy.inject_bridge(page, 5173)
    assert policy.inject_bridge(page, 5173).count(tag) == 1


async def test_the_bridge_streams_into_pages_split_anywhere():
    async def chunks(*parts: bytes):
        for part in parts:
            yield part

    out = [
        chunk
        async for chunk in policy.bridge_into(3000)(
            chunks(b"<!doctype html><he", b"ad><title>t</title>", b"</head><body>b")
        )
    ]
    tag = policy.bridge_tag(3000)
    assert out[0] == b"<!doctype html><head>" + tag + b"<title>t</title>"
    assert out[1:] == [b"</head><body>b"]
    short = [chunk async for chunk in policy.bridge_into(3000)(chunks(b"<p>x"))]
    assert short == [tag + b"<p>x"]


def test_port_views_may_be_framed_by_their_previews_pages():
    out = policy.response_headers(
        [], "https://oc.test", ONE_DOMAIN, "https://k.preview.oc.test"
    )
    assert out[-1] == (
        b"content-security-policy",
        b"frame-ancestors 'self' https://oc.test https://k.preview.oc.test",
    )
