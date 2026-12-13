"""Tests for ProviderResolver and per-model adapter construction."""

from __future__ import annotations

import pytest

from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.contracts.engine import RunOptions
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import (
    ProviderResolver,
    StaticModelResolver,
)
from apps.harness.providers.openrouter import OpenRouterAdapter
from tests.apps.harness.support.fakes import FakeProvider, text_step


@pytest.mark.django_db
def test_provider_resolver_openrouter_adapter(
    organization, provider_account_factory, provider_account_user
) -> None:
    """OpenRouter accounts build OpenRouterAdapter with stored secrets."""
    provider_account_factory(
        "openrouter",
        base_url="https://example.com/v1",
    )
    service = ProviderConfigService()
    resolver = service.build_resolver(organization.id, user_id=provider_account_user.id)
    resolved = resolver.resolve("openrouter/openai/gpt-5")
    assert isinstance(resolved.adapter, OpenRouterAdapter)
    assert resolved.model_id == "openai/gpt-5"
    assert resolved.provider == "openrouter"
    assert resolved.adapter._base_url == "https://example.com/v1"
    with pytest.raises(ValueError, match="no provider prefix"):
        resolver.resolve("openai/gpt-5")


@pytest.mark.django_db
def test_prepared_callback_resolver_routes_without_database_queries(
    organization,
    provider_account_factory,
    provider_account_user,
    django_assert_num_queries,
) -> None:
    """Routing a prepared account-bound adapter is safe on the async run loop."""
    account = provider_account_factory("openrouter")
    resolver = ProviderResolver(
        organization.id,
        user_id=provider_account_user.id,
        account_ids={"openrouter": str(account.id)},
        on_account_used=lambda _account_id: None,
    )
    resolver.prepare_adapters()

    with django_assert_num_queries(0):
        resolved = resolver.resolve("openrouter/acme/test-model")

    assert resolved.model_id == "acme/test-model"
    assert resolved.provider == "openrouter"
    assert resolved.adapter.name == "openrouter"


@pytest.mark.django_db
def test_provider_resolver_missing_connection_raises(
    organization, provider_account_user
) -> None:
    """Missing provider connections raise a clear ValueError."""
    service = ProviderConfigService()
    resolver = service.build_resolver(organization.id, user_id=provider_account_user.id)
    with pytest.raises(ValueError, match="Provider 'chatgpt' is not connected"):
        resolver.resolve("chatgpt/gpt-5.5")


async def test_runner_resolves_per_model_adapter() -> None:
    """HarnessRunner passes bare model ids to the adapter for each step."""
    primary = FakeProvider([text_step("primary")])
    small = FakeProvider([text_step("title-result")])
    primary.name = "openrouter"
    small.name = "chatgpt"

    class RoutingResolver:
        def __call__(self, model_ref: str):
            if model_ref == "chatgpt/gpt-5.5":
                return StaticModelResolver(small, provider_name="chatgpt").resolve(
                    model_ref
                )
            return StaticModelResolver(primary, provider_name="openrouter").resolve(
                model_ref
            )

    runner = HarnessRunner(
        models=ModelBinding(RoutingResolver()),
        tools=__import__(
            "apps.harness.tools", fromlist=["default_tool_registry"]
        ).default_tool_registry(),
    )
    result = await runner.run(
        "hello",
        "title",
        "openrouter/openai/gpt-5",
        "build",
        RunOptions(small_model="chatgpt/gpt-5.5", auto_approve=True),
    )
    assert result.output == "title-result"
    assert small.calls[0]["model"] == "gpt-5.5"
