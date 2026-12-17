"""Housekeeping deletes expired records and clients that never connected."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.oauth_server.models import (
    AuthorizationCode,
    AuthorizationRequest,
    OAuthClient,
    OAuthGrant,
    OAuthToken,
)
from apps.oauth_server.services.housekeeping import (
    REVOKED_GRANT_AGE,
    UNUSED_CLIENT_AGE,
    purge,
)
from apps.oauth_server.services.tokens import TokenService
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.factories import approved_code, registered_client

pytestmark = pytest.mark.django_db


def test_purge_keeps_what_is_still_needed() -> None:
    user = create_user("purge@example.com")
    connected = registered_client(name="Connected")
    code, pair = approved_code(user, connected)
    TokenService().exchange_code(
        {"client_id": connected.client_id, "code": code, "code_verifier": pair.verifier}
    )
    approved_code(user, registered_client(name="Pending"))
    unused = registered_client(name="Unused")
    revoked = registered_client(name="Revoked")
    code, pair = approved_code(user, revoked)
    TokenService().exchange_code(
        {"client_id": revoked.client_id, "code": code, "code_verifier": pair.verifier}
    )
    now = timezone.now()
    OAuthClient.objects.filter(id__in=[unused.id, revoked.id]).update(
        created_at=now - UNUSED_CLIENT_AGE - timedelta(minutes=1)
    )
    OAuthGrant.objects.filter(client=revoked).update(
        revoked_at=now - REVOKED_GRANT_AGE - timedelta(minutes=1)
    )

    purge(now)

    assert set(OAuthClient.objects.values_list("name", flat=True)) == {
        "Connected",
        "Pending",
        "Revoked",
    }
    assert list(OAuthGrant.objects.values_list("client__name", flat=True)) == [
        "Connected"
    ]
    assert OAuthToken.objects.count() == 2

    later = now + timedelta(days=31)
    purge(later)

    assert not OAuthToken.objects.exists()
    assert not AuthorizationCode.objects.exists()
    assert not AuthorizationRequest.objects.exists()
    # Clients whose grants are gone count as unused too.
    assert list(OAuthClient.objects.values_list("name", flat=True)) == ["Connected"]
