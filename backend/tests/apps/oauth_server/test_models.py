"""OAuth records name themselves readably in admin and logs."""

from __future__ import annotations

import pytest

from apps.oauth_server.models import (
    AuthorizationCode,
    AuthorizationRequest,
    OAuthGrant,
    OAuthToken,
)
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.factories import document_client

pytestmark = pytest.mark.django_db


def test_records_describe_themselves() -> None:
    client = document_client()
    user = create_user("names@example.com")
    grant = OAuthGrant(user=user, client=client)
    request = AuthorizationRequest(client=client)
    token = OAuthToken(grant=grant, kind="access")
    code = AuthorizationCode(client=client, user=user)

    assert str(client) == (
        "Claude Code (https://claude.ai/oauth/claude-code-client-metadata)"
    )
    assert str(grant) == "names@example.com → Claude Code"
    assert str(request).startswith(f"{client} (")
    assert str(token) == f"access of {grant.id}"
    assert str(code) == f"{client} ({code.id})"
