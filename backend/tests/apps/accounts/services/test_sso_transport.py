"""The SSO token request: form transport and the code exchange built on it."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from apps.accounts.services import sso_transport
from apps.accounts.services.sso import KeycloakSsoService, SsoProviderConfig
from common.exceptions import AuthenticationError

TOKEN_URL = "https://sso.example.com/token"


@pytest.fixture
def service() -> KeycloakSsoService:
    return KeycloakSsoService(
        SsoProviderConfig(
            enabled=True,
            provider="keycloak",
            issuer="https://sso.example.com/realms/test",
            authorization_endpoint="https://sso.example.com/auth",
            token_endpoint=TOKEN_URL,
            jwks_uri="https://sso.example.com/keys",
            client_id="test-client",
            scope="openid email profile",
        )
    )


def test_post_form_sends_the_form_and_returns_the_answer() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(400, content=b'{"error":"invalid_grant"}')

    response = sso_transport.post_form(
        TOKEN_URL,
        {"grant_type": "authorization_code", "code": "abc"},
        transport=httpx.MockTransport(handler),
    )

    assert response == sso_transport.SsoResponse(400, b'{"error":"invalid_grant"}')
    assert seen[0].method == "POST"
    assert seen[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(seen[0].content.decode()) == {
        "grant_type": ["authorization_code"],
        "code": ["abc"],
    }


def test_post_form_never_follows_a_redirect() -> None:
    """Regression (BE-6): a 3xx answer is returned, the form is not re-sent."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            302, headers={"Location": "https://attacker.example/collect"}
        )

    response = sso_transport.post_form(
        TOKEN_URL, {"code": "abc"}, transport=httpx.MockTransport(handler)
    )

    assert response == sso_transport.SsoResponse(302, b"")
    assert seen == [TOKEN_URL]


def test_post_form_reports_an_unreachable_provider() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(sso_transport.SsoProviderUnreachableError):
        sso_transport.post_form(
            TOKEN_URL, {"code": "abc"}, transport=httpx.MockTransport(handler)
        )


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (sso_transport.SsoResponse(401, b"denied"), "SSO code exchange failed"),
        (
            sso_transport.SsoResponse(200, b'{"access_token":"a"}'),
            "SSO response did not include an ID token",
        ),
        (
            sso_transport.SsoResponse(200, b'["id_token"]'),
            "SSO response did not include an ID token",
        ),
        (sso_transport.SsoResponse(302, b""), "SSO code exchange failed"),
        (
            sso_transport.SsoResponse(200, b"<html>login</html>"),
            "SSO response did not include an ID token",
        ),
        (
            sso_transport.SsoResponse(200, b"\xff\xfe"),
            "SSO response did not include an ID token",
        ),
        (None, "SSO provider is unreachable"),
    ],
    ids=[
        "refused",
        "no-id-token",
        "not-an-object",
        "redirect",
        "not-json",
        "not-utf8",
        "unreachable",
    ],
)
def test_code_exchange_refuses_failed_answers(
    service: KeycloakSsoService,
    monkeypatch: pytest.MonkeyPatch,
    answer: sso_transport.SsoResponse | None,
    message: str,
) -> None:
    def post_form(url: str, form: dict[str, str]) -> sso_transport.SsoResponse:
        if answer is None:
            raise sso_transport.SsoProviderUnreachableError("timed out")
        return answer

    monkeypatch.setattr(sso_transport, "post_form", post_form)

    with pytest.raises(AuthenticationError) as error:
        service.exchange_code_for_user(code="abc", redirect_uri="https://cp/cb")

    assert error.value.message == message


def test_code_exchange_returns_the_id_token(
    service: KeycloakSsoService, monkeypatch: pytest.MonkeyPatch, settings
) -> None:
    settings.SSO_KEYCLOAK_CLIENT_SECRET = "client-secret"
    forms: list[dict[str, str]] = []

    def post_form(url: str, form: dict[str, str]) -> sso_transport.SsoResponse:
        assert url == TOKEN_URL
        forms.append(form)
        return sso_transport.SsoResponse(200, b'{"id_token":"the-id-token"}')

    monkeypatch.setattr(sso_transport, "post_form", post_form)

    id_token = service._exchange_code_for_id_token(
        code="abc", redirect_uri="https://cp/cb"
    )

    assert id_token == "the-id-token"
    assert forms == [
        {
            "grant_type": "authorization_code",
            "client_id": "test-client",
            "code": "abc",
            "redirect_uri": "https://cp/cb",
            "client_secret": "client-secret",
        }
    ]
