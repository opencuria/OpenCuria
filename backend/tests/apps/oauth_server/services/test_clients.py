"""Clients: fetched metadata documents and dynamic registration."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.oauth_server import client_metadata
from apps.oauth_server.errors import ClientError, OAuthError
from apps.oauth_server.models import ClientKind, OAuthClient
from apps.oauth_server.services import clients
from apps.oauth_server.services.clients import ClientService
from tests.apps.oauth_server.factories import (
    CLAUDE_CALLBACK,
    CLAUDE_CODE,
    document_client,
    registered_client,
)

pytestmark = pytest.mark.django_db

#: Claude Code's metadata document, as claude.ai serves it.
DOCUMENT = {
    "client_id": CLAUDE_CODE,
    "client_name": "Claude Code",
    "client_uri": "https://claude.ai",
    "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "application_type": "native",
    "token_endpoint_auth_method": "none",
}


@pytest.fixture
def document() -> dict[str, object]:
    """The document a test serves; tests change it before fetching."""
    return dict(DOCUMENT)


@pytest.fixture
def fetched(monkeypatch, document) -> list[str]:
    """Serve the test's document and record the fetches."""
    urls: list[str] = []

    def fetch(url: str) -> client_metadata.ClientDocument:
        urls.append(url)
        return client_metadata.ClientDocument(body=dict(document), cache_seconds=600)

    monkeypatch.setattr(clients.client_metadata, "fetch", fetch)
    return urls


def test_a_metadata_document_client_is_fetched_once_while_fresh(fetched) -> None:
    service = ClientService()

    client = service.for_authorization(CLAUDE_CODE)
    again = service.for_authorization(CLAUDE_CODE)

    assert fetched == [CLAUDE_CODE]
    assert again.id == client.id
    assert client.kind == ClientKind.METADATA_DOCUMENT
    assert client.name == "Claude Code"
    assert client.redirect_uris == DOCUMENT["redirect_uris"]
    assert client.metadata_expires_at is not None
    assert client.metadata_expires_at > timezone.now() + timedelta(seconds=590)


def test_a_stale_document_is_fetched_again(fetched, monkeypatch) -> None:
    stale = document_client(name="Old name")
    OAuthClient.objects.filter(id=stale.id).update(
        metadata_expires_at=timezone.now() - timedelta(seconds=1)
    )

    client = ClientService().for_authorization(CLAUDE_CODE)

    assert fetched == [CLAUDE_CODE]
    assert client.id == stale.id
    assert client.name == "Claude Code"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"client_id": "https://evil.example/doc"}, "client_id differs"),
        ({"client_secret": "s3cret"}, "client secret"),
        ({"token_endpoint_auth_method": "client_secret_post"}, "not a public client"),
        ({"grant_types": ["client_credentials"]}, "authorization_code"),
        ({"grant_types": "authorization_code"}, "authorization_code"),
        ({"response_types": ["token"]}, "include code"),
        ({"redirect_uris": []}, "non-empty list"),
        ({"redirect_uris": [3]}, "must be strings"),
        ({"redirect_uris": ["cursor://x/cb", "http://evil.example/cb"]}, "https://"),
    ],
)
def test_invalid_documents_are_refused(fetched, document, changes, reason) -> None:
    document.update(changes)
    with pytest.raises(ClientError, match=reason) as refused:
        ClientService().for_authorization(CLAUDE_CODE)
    assert "claude.ai" in refused.value.message
    assert not OAuthClient.objects.exists()


def test_documents_without_name_use_their_host_and_drop_bad_redirects(
    fetched, document
) -> None:
    del document["client_name"]
    document["redirect_uris"] = [
        "cursor://anysphere/cb",
        CLAUDE_CALLBACK,
        CLAUDE_CALLBACK,
    ]
    client = ClientService().for_authorization(CLAUDE_CODE)
    assert client.name == "claude.ai"
    assert client.redirect_uris == [CLAUDE_CALLBACK]


def test_unreachable_documents_are_reported(monkeypatch) -> None:
    def failing(_url: str):
        raise client_metadata.ClientMetadataError("it answered HTTP 500")

    monkeypatch.setattr(clients.client_metadata, "fetch", failing)

    with pytest.raises(ClientError, match=r"claude\.ai could not be loaded"):
        ClientService().for_authorization(CLAUDE_CODE)


def test_registered_clients_are_found_by_id_and_unknown_ones_refused() -> None:
    client = registered_client()
    service = ClientService()

    assert service.for_authorization(client.client_id).id == client.id
    assert service.get(client.client_id) == client
    assert service.get("") is None
    for unknown in ("ocdcr_unknown", ""):
        with pytest.raises(ClientError, match="unknown to OpenCuria"):
            service.for_authorization(unknown)


def test_dynamic_registration_makes_a_public_client() -> None:
    response = ClientService().register(
        {
            "client_name": "  Claude\n  ",
            "redirect_uris": [
                CLAUDE_CALLBACK,
                "cursor://anysphere.cursor-mcp/oauth/callback",
                "http://localhost:8787/callback",
            ],
            "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "client_secret_post",
        }
    )

    client = OAuthClient.objects.get(client_id=response["client_id"])
    assert response["client_id"].startswith("ocdcr_")
    assert response["client_name"] == "Claude"
    # Unsupported schemes are left out, the secret method replaced.
    assert response["redirect_uris"] == [
        CLAUDE_CALLBACK,
        "http://localhost:8787/callback",
    ]
    assert response["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in response
    assert client.kind == ClientKind.REGISTERED
    assert response["client_id_issued_at"] == int(client.created_at.timestamp())


def test_registration_names_unnamed_clients_after_their_redirect_host() -> None:
    response = ClientService().register({"redirect_uris": [CLAUDE_CALLBACK]})
    assert response["client_name"] == "claude.ai"


@pytest.mark.parametrize(
    ("metadata", "error"),
    [
        ({}, "invalid_redirect_uri"),
        ({"redirect_uris": ["http://example.com/cb"]}, "invalid_redirect_uri"),
        (
            {"redirect_uris": [CLAUDE_CALLBACK], "grant_types": ["implicit"]},
            "invalid_client_metadata",
        ),
    ],
)
def test_registration_refuses_unusable_metadata(metadata, error) -> None:
    with pytest.raises(OAuthError) as refused:
        ClientService().register(metadata)
    assert refused.value.code == error
    assert not OAuthClient.objects.exists()
