"""Tests for Codex credentials resolved through the provider account ACL."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.engines.codex.auth import (
    CodexAuthConfiguration,
    refresh_codex_auth,
    resolve_codex_auth,
)
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.organizations.repositories import MembershipRepository
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.accounts.factories import create_user

CHATGPT_MODEL = "chatgpt/gpt-6.1-sol"
ROUTER_MODEL = "openrouter/vendor/coder"


def _auth(provider: str = "chatgpt", **credentials) -> CodexAuthConfiguration:
    return CodexAuthConfiguration(
        provider_id=provider,
        connection_id=uuid.UUID(int=1),
        credentials=credentials or {"access": "tok", "account_id": "acct"},
    )


def test_openrouter_uses_an_api_key_and_chatgpt_a_login() -> None:
    router = _auth("openrouter", api_key="sk-router")
    assert router.secret_env == {"OPENCURIA_CODEX_API_KEY": "sk-router"}
    assert router.login_data == {}
    chatgpt = _auth()
    assert chatgpt.secret_env == {}
    assert chatgpt.login_data == {
        "type": "chatgptAuthTokens",
        "accessToken": "tok",
        "chatgptAccountId": "acct",
    }
    assert "tok" not in repr(chatgpt)
    assert "sk-router" not in repr(router)


async def test_refresh_answers_for_the_bound_account_only() -> None:
    auth = _auth()
    fresh = _auth(access="new", account_id="acct")

    async def callback() -> CodexAuthConfiguration:
        return fresh

    assert await refresh_codex_auth(auth, callback, "acct") is fresh
    assert await refresh_codex_auth(auth, callback, None) is fresh
    with pytest.raises(RuntimeError, match="account mismatch"):
        await refresh_codex_auth(auth, callback, "other")


async def test_refresh_needs_chatgpt_and_a_callback() -> None:
    async def callback() -> CodexAuthConfiguration:
        raise AssertionError("never called")

    with pytest.raises(RuntimeError, match="refresh unavailable"):
        await refresh_codex_auth(_auth(), None, "acct")
    with pytest.raises(RuntimeError, match="refresh unavailable"):
        await refresh_codex_auth(_auth("openrouter", api_key="k"), callback, None)


@pytest.mark.parametrize(
    "fresh",
    [
        CodexAuthConfiguration("openrouter", uuid.UUID(int=1), {"api_key": "k"}),
        CodexAuthConfiguration("chatgpt", uuid.UUID(int=2), {"access": "a"}),
    ],
)
async def test_refresh_refuses_a_changed_identity(fresh) -> None:
    async def callback() -> CodexAuthConfiguration:
        return fresh

    with pytest.raises(RuntimeError, match="identity changed"):
        await refresh_codex_auth(_auth(), callback, "acct")


@pytest.fixture
def member(organization):
    user = create_user(f"codex-auth-{uuid.uuid4().hex[:10]}@example.com", "secret")
    MembershipRepository.create(user=user, organization=organization)
    return user


def _save(organization, user, provider: str, **payload):
    return ProviderAccountService().save_account(
        organization_id=organization.id, user=user, provider=provider, payload=payload
    )


@pytest.mark.django_db
def test_selected_personal_accounts_resolve(organization, member) -> None:
    router = _save(
        organization,
        member,
        "openrouter",
        api_key="sk",
        base_url="https://router.example/api/v1",
    )
    ProviderAccountService().select_account(
        organization.id, member.id, "openrouter", router.id
    )
    auth = resolve_codex_auth(organization.id, member.id, None, ROUTER_MODEL)
    assert (auth.provider_id, auth.connection_id) == ("openrouter", router.id)
    assert auth.base_url == "https://router.example/api/v1"
    assert auth.secret_env == {"OPENCURIA_CODEX_API_KEY": "sk"}
    snapshot = resolve_codex_auth(
        organization.id, member.id, {"openrouter": str(router.id)}, ROUTER_MODEL
    )
    assert snapshot.connection_id == router.id


@pytest.mark.django_db
def test_resolution_fails_closed(organization, member) -> None:
    router = _save(organization, member, "openrouter", api_key="sk")
    with pytest.raises(AuthenticationError, match="A user is required"):
        resolve_codex_auth(organization.id, None, None, ROUTER_MODEL)
    with pytest.raises(AuthenticationError, match="No openrouter account selected"):
        resolve_codex_auth(organization.id, member.id, {}, ROUTER_MODEL)
    with pytest.raises(NotFoundError):
        resolve_codex_auth(organization.id, member.id, None, CHATGPT_MODEL)
    with pytest.raises(NotFoundError):
        resolve_codex_auth(
            organization.id, member.id, {"chatgpt": str(router.id)}, CHATGPT_MODEL
        )


@pytest.mark.django_db
@pytest.mark.parametrize("missing", ["access", "refresh", "account_id"])
def test_incomplete_chatgpt_tokens_need_a_reconnect(
    organization, member, monkeypatch, missing
) -> None:
    tokens = {"access": "a", "refresh": "r", "account_id": "acct"}
    account = _save(organization, member, "chatgpt", **tokens)
    snapshot = {"chatgpt": str(account.id)}
    assert resolve_codex_auth(organization.id, member.id, snapshot, CHATGPT_MODEL)
    monkeypatch.setattr(
        ProviderAccountService,
        "get_workspace_credentials",
        lambda self, account, user_id: {**tokens, missing: ""},
    )
    with pytest.raises(AuthenticationError, match="Reconnect your chatgpt account"):
        resolve_codex_auth(organization.id, member.id, snapshot, CHATGPT_MODEL)
