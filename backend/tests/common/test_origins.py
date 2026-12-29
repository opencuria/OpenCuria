"""Origin checks of endpoints with a cookie login."""

from __future__ import annotations

import pytest

from common.origins import (
    header_value,
    host_origin,
    normalize_origin,
    origin_allowed,
    web_app_origins,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://Example.COM", "https://example.com"),
        ("https://example.com:443", "https://example.com"),
        ("http://example.com:80/", "http://example.com"),
        ("http://127.0.0.1:5173", "http://127.0.0.1:5173"),
        ("http://[::1]:8000", "http://[::1]:8000"),
        ("null", None),
        ("", None),
        ("file:///etc", None),
        ("https://example.com/path", None),
        ("https://user@example.com", None),
        ("https://example.com?x=1", None),
        ("http://example.com:99999", None),
    ],
)
def test_origins_normalize_to_scheme_host_and_non_default_port(value, expected):
    assert normalize_origin(value) == expected


def test_host_origin_follows_the_proxy_scheme_and_the_host_header():
    behind_proxy = [(b"host", b"Example.com"), (b"x-forwarded-proto", b"https")]
    assert host_origin({"scheme": "ws"}, behind_proxy) == "https://example.com"
    direct = [(b"host", b"127.0.0.1:8000")]
    assert host_origin({"scheme": "ws"}, direct) == "http://127.0.0.1:8000"
    assert host_origin({"scheme": "wss"}, direct) == "https://127.0.0.1:8000"
    assert host_origin({}, []) is None


def test_web_app_origins_are_the_public_url_and_csrf_origins(settings):
    settings.PUBLIC_URL = "https://opencuria.example.com/"
    settings.CSRF_TRUSTED_ORIGINS = ["https://alt.example.com", "not an origin"]
    assert web_app_origins() == {
        "https://opencuria.example.com",
        "https://alt.example.com",
    }


def test_only_absent_or_listed_origins_are_allowed():
    allowed = {"https://example.com"}
    assert origin_allowed([], allowed)
    assert origin_allowed([(b"origin", b"https://example.com:443")], allowed)
    assert not origin_allowed([(b"origin", b"https://evil.example")], allowed)
    assert not origin_allowed([(b"origin", b"null")], allowed)
    assert header_value([(b"Origin", b" x ")], b"origin") == "x"
