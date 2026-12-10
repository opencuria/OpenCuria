"""SSO failures are logged by exception type, never with the exception text."""

from __future__ import annotations

import jwt
import pytest

from apps.accounts.services import sso_transport
from apps.accounts.services.sso import KeycloakSsoService, SsoProviderConfig
from common.exceptions import AuthenticationError
from tests.support.rendered_logs import SECRET, rendered_logs


@pytest.fixture
def service() -> KeycloakSsoService:
    return KeycloakSsoService(
        SsoProviderConfig(
            enabled=True,
            provider="keycloak",
            issuer="https://sso.example.com/realms/test",
            authorization_endpoint="https://sso.example.com/auth",
            token_endpoint="https://sso.example.com/token",
            jwks_uri="https://sso.example.com/keys",
            client_id="test-client",
            scope="openid email profile",
        )
    )


def test_an_unreachable_provider_is_logged_without_the_error_text(
    service: KeycloakSsoService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post_form(url: str, form: dict[str, str]) -> sso_transport.SsoResponse:
        raise sso_transport.SsoProviderUnreachableError(f"no route: {SECRET}")

    monkeypatch.setattr(sso_transport, "post_form", post_form)

    with rendered_logs() as logs, pytest.raises(AuthenticationError):
        service.exchange_code_for_user(code="abc", redirect_uri="https://cp/cb")

    logs.assert_secret_safe(
        "sso_code_exchange_unreachable", error="SsoProviderUnreachableError"
    )


def test_an_invalid_id_token_is_logged_by_its_error_type_only(
    service: KeycloakSsoService, monkeypatch: pytest.MonkeyPatch
) -> None:
    class RefusingKeys:
        def __init__(self, uri: str) -> None:
            self.uri = uri

        def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
            raise jwt.PyJWKClientError(f"no key for {token}")

    monkeypatch.setattr(jwt, "PyJWKClient", RefusingKeys)

    with rendered_logs() as logs, pytest.raises(AuthenticationError, match="Invalid"):
        service._validate_id_token(f"token-{SECRET}")

    logs.assert_type_only("sso_id_token_invalid", "PyJWKClientError")
