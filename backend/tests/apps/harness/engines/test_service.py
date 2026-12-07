"""Tests for the engine catalog: connection flags, model lists and Codex admission."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.engines.codex.catalog import DEFAULT_CODEX_MODEL, chatgpt_models
from apps.harness.engines.service import EngineCatalogService
from apps.harness.provider_accounts.catalog import clear_models_cache
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.base import ProviderResponseError
from apps.harness.providers.models_catalog import normalize_openrouter_catalog
from apps.organizations.repositories import MembershipRepository
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.accounts.factories import create_user

CHATGPT = {"access": "a", "refresh": "r", "expires": 1, "account_id": "acct"}


@pytest.fixture
def member(organization):
    user = create_user(f"catalog-{uuid.uuid4().hex[:10]}@example.com", "secret")
    MembershipRepository.create(user=user, organization=organization)
    return user


def _personal(organization, user, provider, **payload):
    accounts = ProviderAccountService()
    account = accounts.save_account(
        organization_id=organization.id, user=user, provider=provider, payload=payload
    )
    accounts.select_account(organization.id, user.id, provider, account.id)
    return account


def _connected(organization, user) -> dict[str, bool]:
    rows = EngineCatalogService().list_engines(organization.id, user.id)
    return {row["id"]: row["connected"] for row in rows}


@pytest.mark.django_db
def test_engines_connect_only_with_personal_accounts(
    organization, member, provider_account_factory
) -> None:
    assert _connected(organization, member) == {
        "native": True,
        "claude": False,
        "codex": False,
    }
    shared = provider_account_factory("chatgpt", **CHATGPT)
    ProviderAccountService().select_account(
        organization.id, member.id, "chatgpt", shared.id
    )
    assert _connected(organization, member)["codex"] is False
    _personal(organization, member, "claude-agent", token="tok")
    assert _connected(organization, member) == {
        "native": True,
        "claude": True,
        "codex": False,
    }
    _personal(organization, member, "chatgpt", **CHATGPT)
    assert _connected(organization, member)["codex"] is True


@pytest.mark.django_db
def test_model_lists_per_engine(organization, member) -> None:
    catalog = EngineCatalogService()
    claude = catalog.list_models("claude", organization.id, member.id)
    assert {model.provider for model in claude} == {"claude"}
    assert catalog.list_models("codex", organization.id, member.id) == []
    with pytest.raises(NotFoundError):
        catalog.list_models("invented", organization.id, member.id)
    _personal(organization, member, "chatgpt", **CHATGPT)
    codex = catalog.list_models("codex", organization.id, member.id)
    assert [model.id for model in codex] == [m.id for m in chatgpt_models()]


@pytest.mark.django_db
def test_codex_account_snapshots_must_match_their_provider(
    organization, member
) -> None:
    router = _personal(organization, member, "openrouter", api_key="sk")
    catalog = EngineCatalogService()
    with pytest.raises(ValueError, match="does not match Codex provider"):
        catalog.list_models(
            "codex", organization.id, member.id, account_ids={"chatgpt": str(router.id)}
        )
    # Providers outside Codex are ignored, not consulted.
    assert (
        catalog.list_models(
            "codex",
            organization.id,
            member.id,
            account_ids={"amazon-bedrock": str(router.id)},
        )
        == []
    )


@pytest.mark.django_db
def test_codex_configuration_needs_a_supported_model(
    organization, member, monkeypatch
) -> None:
    _personal(organization, member, "chatgpt", **CHATGPT)
    catalog = EngineCatalogService()
    assert catalog.validate_codex_config(organization.id, member.id, None, "") == (
        DEFAULT_CODEX_MODEL,
        "high",
    )
    _personal(organization, member, "openrouter", api_key="sk")
    clear_models_cache()
    monkeypatch.setattr(
        "apps.harness.providers.models_catalog.fetch_openrouter_models",
        lambda **kwargs: normalize_openrouter_catalog(
            {
                "data": [
                    {"id": "vendor/coder", "supported_parameters": ["tools"]},
                    {"id": "vendor/chat", "supported_parameters": []},
                ]
            }
        ),
    )
    assert catalog.validate_codex_config(
        organization.id, member.id, "openrouter/vendor/coder", ""
    ) == ("openrouter/vendor/coder", "")
    for model in ("openrouter/vendor/chat", "openrouter/vendor/unknown"):
        with pytest.raises(ValueError, match="Unsupported Codex model"):
            catalog.validate_codex_config(organization.id, member.id, model, "")


@pytest.mark.django_db
def test_codex_configuration_with_an_empty_snapshot_is_refused(
    organization, member
) -> None:
    """An explicit snapshot without the provider never falls back to the selection."""
    _personal(organization, member, "chatgpt", **CHATGPT)
    with pytest.raises(AuthenticationError, match="No chatgpt account selected"):
        EngineCatalogService().validate_codex_config(
            organization.id, member.id, DEFAULT_CODEX_MODEL, "", account_ids={}
        )


@pytest.mark.django_db
def test_catalog_failures_become_validation_errors(
    organization, member, monkeypatch
) -> None:
    _personal(organization, member, "chatgpt", **CHATGPT)

    def fail(*args, **kwargs):
        raise ProviderResponseError("upstream down", provider="chatgpt")

    monkeypatch.setattr(EngineCatalogService, "list_models", fail)
    with pytest.raises(ValueError, match="temporarily unavailable"):
        EngineCatalogService().validate_codex_config(
            organization.id, member.id, DEFAULT_CODEX_MODEL, ""
        )
