"""Connected apps: the user's grants, listed and revoked by the user."""

from __future__ import annotations

import uuid

import pytest

from apps.accounts.services.password_reset import (
    EMAIL_LINK_LIFETIME,
    PasswordResetService,
)
from apps.oauth_server.models import OAuthGrant
from apps.oauth_server.services.connected_apps import ConnectedAppService
from apps.oauth_server.services.tokens import TokenService
from common.exceptions import NotFoundError
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.factories import (
    approved_code,
    document_client,
    registered_client,
)

pytestmark = pytest.mark.django_db


def _connect(user, client) -> str:
    """Connect *client* for *user*; return its access token."""
    code, pair = approved_code(user, client)
    return (
        TokenService()
        .exchange_code(
            {
                "client_id": client.client_id,
                "code": code,
                "code_verifier": pair.verifier,
            }
        )
        .access_token
    )


def test_users_see_their_active_apps_newest_first() -> None:
    user = create_user("apps@example.com")
    other = create_user("other@example.com")
    _connect(user, document_client())
    _connect(user, registered_client(name="Claude"))
    _connect(other, registered_client(name="Elsewhere"))
    revoked = _connect(user, registered_client(name="Gone"))
    ConnectedAppService().revoke(user, OAuthGrant.objects.get(client__name="Gone").id)
    assert TokenService().authenticate(revoked) is None

    apps = ConnectedAppService().list(user)

    assert [(app.name, app.host) for app in apps] == [
        ("Claude", None),
        ("Claude Code", "claude.ai"),
    ]
    assert apps[0].last_used_at is None


def test_recovering_the_account_ends_every_connected_app(settings) -> None:
    settings.PUBLIC_URL = "http://testserver"
    user = create_user("apps@example.com", password="old-password-value")
    other = create_user("other@example.com")
    planted = _connect(user, document_client())
    foreign = _connect(other, registered_client(name="Elsewhere"))
    link = PasswordResetService().link(user, EMAIL_LINK_LIFETIME)

    PasswordResetService().reset(
        link.url.rpartition("/")[2], "a-much-better-passphrase-42"
    )

    assert TokenService().authenticate(planted) is None
    assert TokenService().authenticate(foreign) is not None
    assert ConnectedAppService().list(user) == []


def test_revoking_ends_the_access_at_once_and_only_for_the_owner() -> None:
    user = create_user("apps@example.com")
    intruder = create_user("intruder@example.com")
    token = _connect(user, document_client())
    grant = OAuthGrant.objects.get()
    service = ConnectedAppService()

    for who, which in ((intruder, grant.id), (user, uuid.uuid4())):
        with pytest.raises(NotFoundError):
            service.revoke(who, which)
    assert TokenService().authenticate(token) is not None

    service.revoke(user, grant.id)

    assert TokenService().authenticate(token) is None
    assert service.list(user) == []
    with pytest.raises(NotFoundError):
        service.revoke(user, grant.id)
