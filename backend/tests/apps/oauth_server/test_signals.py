"""A recovered account keeps no connected app."""

from __future__ import annotations

import pytest

from apps.accounts.services.password_reset import (
    EMAIL_LINK_LIFETIME,
    PasswordResetService,
)
from apps.oauth_server import signals
from apps.oauth_server.services.connected_apps import ConnectedAppService
from apps.oauth_server.services.tokens import TokenService
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.factories import (
    connect_app,
    document_client,
    registered_client,
)

pytestmark = pytest.mark.django_db


def test_recovering_the_account_ends_every_connected_app(settings) -> None:
    settings.PUBLIC_URL = "http://testserver"
    user = create_user("apps@example.com", password="old-password-value")
    other = create_user("other@example.com")
    planted = connect_app(user, document_client())
    foreign = connect_app(other, registered_client(name="Elsewhere"))
    link = PasswordResetService().link(user, EMAIL_LINK_LIFETIME)

    PasswordResetService().reset(
        link.url.rpartition("/")[2], "a-much-better-passphrase-42"
    )

    assert TokenService().authenticate(planted) is None
    assert TokenService().authenticate(foreign) is not None
    assert ConnectedAppService().list(user) == []


def test_the_receiver_ends_the_apps_of_its_user_alone() -> None:
    user, other = create_user("apps@example.com"), create_user("other@example.com")
    connect_app(user, document_client())
    foreign = connect_app(other, registered_client())

    signals.end_connected_apps(user=user, signal=None)

    assert ConnectedAppService().list(user) == []
    assert TokenService().authenticate(foreign) is not None
