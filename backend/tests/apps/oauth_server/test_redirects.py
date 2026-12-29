"""Redirect URIs: HTTPS exactly, loopback addresses with any port."""

from __future__ import annotations

import pytest

from apps.oauth_server import redirects


@pytest.mark.parametrize(
    ("uri", "allowed", "loopback"),
    [
        ("https://claude.ai/api/mcp/auth_callback", True, False),
        ("http://localhost:3118/callback", True, True),
        ("http://127.0.0.1/callback", True, True),
        ("http://[::1]:9000/cb", True, True),
        ("http://example.com/callback", False, False),
        ("https://localhost/callback", True, False),
        ("cursor://anysphere.cursor-mcp/oauth/callback", False, False),
        ("https://claude.ai/cb#fragment", False, False),
        ("https://user@claude.ai/cb", False, False),
        ("https://claude.ai:0/cb", False, False),
        ("https://claude.ai/cb with space", False, False),
        ("https:///no-host", False, False),
        ("https://[bad/cb", False, False),
        ("", False, False),
        ("https://claude.ai/" + "a" * 2048, False, False),
    ],
)
def test_only_https_and_loopback_redirects_are_allowed(
    uri: str, allowed: bool, loopback: bool
) -> None:
    assert redirects.is_allowed(uri) is allowed
    assert redirects.is_loopback(uri) is loopback


@pytest.mark.parametrize(
    ("registered", "requested", "matches"),
    [
        # Claude Code declares its loopback URIs without a port.
        ("http://localhost/callback", "http://localhost:3118/callback", True),
        ("http://127.0.0.1/callback", "http://127.0.0.1:51000/callback", True),
        ("http://[::1]:1/cb", "http://[::1]:2/cb", True),
        ("http://localhost/callback", "http://127.0.0.1:3118/callback", False),
        ("http://localhost/callback", "http://localhost:3118/other", False),
        ("http://localhost/callback?a=1", "http://localhost:1/callback?a=2", False),
        ("http://localhost", "http://localhost:4000/", True),
        # HTTPS compares exactly, ports included.
        (
            "https://claude.ai/api/mcp/auth_callback",
            "https://claude.ai/api/mcp/auth_callback",
            True,
        ),
        ("https://claude.ai/cb", "https://claude.ai:8443/cb", False),
        ("https://claude.ai/cb", "https://claude.ai/cb/", False),
        ("http://localhost/callback", "https://localhost/callback", False),
    ],
)
def test_loopback_redirects_match_on_any_port(
    registered: str, requested: str, matches: bool
) -> None:
    assert redirects.matches(registered, requested) is matches


def test_hosts_and_query_parameters() -> None:
    assert redirects.host_of("https://claude.ai/api/mcp/auth_callback") == "claude.ai"
    assert redirects.host_of("not a url") == ""
    assert (
        redirects.with_params("https://app.test/cb?keep=1", {"code": "a b"})
        == "https://app.test/cb?keep=1&code=a+b"
    )
