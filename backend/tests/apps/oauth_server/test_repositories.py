"""Repositories: what services rely on beyond plain reads and writes."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.oauth_server.models import ClientKind
from apps.oauth_server.repositories import (
    Authorization,
    AuthorizationRepository,
    ClientRecord,
    ClientRepository,
    GrantRepository,
)
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.factories import CLAUDE_CODE, document_client

pytestmark = pytest.mark.django_db


def test_a_document_client_is_updated_in_place() -> None:
    first = document_client(name="Old")
    expires = timezone.now() + timedelta(hours=2)

    saved = ClientRepository.save_document(
        ClientRecord(CLAUDE_CODE, "Claude Code", ["https://claude.ai/cb"]), expires
    )

    assert saved.id == first.id
    assert (saved.name, saved.redirect_uris) == (
        "Claude Code",
        ["https://claude.ai/cb"],
    )
    assert saved.kind == ClientKind.METADATA_DOCUMENT
    assert ClientRepository.get(CLAUDE_CODE) == saved


def test_requests_are_deleted_once_and_grants_revoked_once() -> None:
    user = create_user("repo@example.com")
    client = document_client()
    authorization = Authorization(
        client=client,
        redirect_uri="http://localhost:1/callback",
        code_challenge="c" * 43,
        scope="mcp",
        resource="https://opencuria.example.com/api/v1/mcp",
    )
    now = timezone.now()
    request = AuthorizationRepository.create_request(
        authorization, state="s", expires_at=now + timedelta(minutes=1)
    )
    assert AuthorizationRepository.get_live_request(request.id, now) == request
    assert AuthorizationRepository.delete_request(request) is True
    assert AuthorizationRepository.delete_request(request) is False

    grant = GrantRepository.create(authorization, user)
    GrantRepository.revoke(grant.id, now)
    GrantRepository.revoke(grant.id, now + timedelta(hours=1))
    grant.refresh_from_db()
    assert grant.revoked_at == now
    assert GrantRepository.get_active(grant.id, user) is None

    GrantRepository.touch(grant, now)
    assert grant.last_used_at == now
