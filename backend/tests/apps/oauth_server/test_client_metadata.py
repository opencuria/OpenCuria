"""Client ID Metadata Documents: URL form, caching headers, bounded fetch."""

from __future__ import annotations

import pytest

from apps.credentials.exceptions import OAuthError
from apps.oauth_server import client_metadata


@pytest.mark.parametrize(
    ("client_id", "is_document"),
    [
        ("https://claude.ai/oauth/claude-code-client-metadata", True),
        ("https://app.example.com:8443/client.json", True),
        ("http://claude.ai/oauth/metadata", False),
        ("https://claude.ai", False),
        ("https://claude.ai/", False),
        ("https://claude.ai/a/../b", False),
        ("https://claude.ai/./b", False),
        ("https://claude.ai/b#x", False),
        ("https://user@claude.ai/b", False),
        ("https://claude.ai:0/b", False),
        ("https://claude.ai/b c", False),
        ("https://claude.ai/ä", False),
        ("https://[bad/b", False),
        ("ocdcr_abc", False),
        ("", False),
    ],
)
def test_document_urls_are_https_with_a_path(client_id: str, is_document: bool) -> None:
    assert client_metadata.is_document_url(client_id) is is_document


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("", client_metadata.DEFAULT_CACHE_SECONDS),
        ("public, max-age=600", 600),
        ('s-maxage="120"', 120),
        ("max-age=99999999", client_metadata.MAX_CACHE_SECONDS),
        ("no-store", 0),
        ("private, no-cache", 0),
    ],
)
def test_documents_are_reused_as_their_headers_allow(header: str, seconds: int) -> None:
    assert client_metadata.cache_seconds(header) == seconds


def test_fetch_returns_the_json_object_and_its_cache_time(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def request(method: str, url: str):
        calls.append((method, url))
        return 200, {"cache-control": "max-age=60"}, {"client_id": url}

    monkeypatch.setattr(client_metadata.transport, "request", request)

    document = client_metadata.fetch("https://app.example.com/client")

    assert calls == [("GET", "https://app.example.com/client")]
    assert document.body == {"client_id": "https://app.example.com/client"}
    assert document.cache_seconds == 60


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((404, {}, {"error": "x"}), "HTTP 404"),
        ((200, {}, ["not", "an", "object"]), "not a JSON object"),
        ((200, {}, None), "not a JSON object"),
    ],
)
def test_fetch_refuses_errors_and_non_objects(monkeypatch, answer, message) -> None:
    monkeypatch.setattr(client_metadata.transport, "request", lambda *_a: answer)

    with pytest.raises(client_metadata.ClientMetadataError, match=message):
        client_metadata.fetch("https://app.example.com/client")


def test_fetch_never_reaches_private_addresses() -> None:
    # The pinned transport resolves the host and refuses loopback answers.
    with pytest.raises(client_metadata.ClientMetadataError, match="private or local"):
        client_metadata.fetch("https://127.0.0.1/client")


def test_transport_failures_become_metadata_errors(monkeypatch) -> None:
    def failing(*_args):
        raise OAuthError("OAuth endpoint request failed")

    monkeypatch.setattr(client_metadata.transport, "request", failing)

    with pytest.raises(client_metadata.ClientMetadataError, match="request failed"):
        client_metadata.fetch("https://app.example.com/client")
