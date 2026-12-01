"""Tests for the OpenRouter model catalog normalize/fetch/cache helpers."""

from __future__ import annotations

import httpx
import pytest

from apps.harness.provider_accounts.catalog import (
    clear_models_cache,
    list_merged_provider_models,
)
from apps.harness.providers.base import ProviderAuthError
from apps.harness.providers.bedrock_converse import resolve_bedrock_model_id
from apps.harness.providers.model_ref import namespaced_model_id, parse_model_ref
from apps.harness.providers.models_catalog import (
    bedrock_models,
    fetch_openrouter_models,
    normalize_openrouter_catalog,
)


def test_normalize_openrouter_catalog_extracts_effort_and_tools() -> None:
    """Reasoning efforts and tool support are copied from OpenRouter fields."""
    models = normalize_openrouter_catalog(
        {
            "data": [
                {
                    "id": "openai/gpt-5",
                    "name": "GPT-5",
                    "supported_parameters": ["tools", "reasoning"],
                    "reasoning": {
                        "supported_efforts": ["low", "medium", "high"],
                        "default_effort": "medium",
                    },
                },
                {"id": "plain/model", "name": "Plain", "supported_parameters": []},
                {"id": ""},
            ]
        }
    )
    assert len(models) == 2
    assert models[0].id == "openai/gpt-5"
    assert models[0].provider == "openrouter"
    assert models[0].reasoning_efforts == ("low", "medium", "high")
    assert models[0].default_effort == "medium"
    assert models[0].supports_tools is True
    assert models[1].reasoning_efforts == ()
    assert models[1].supports_tools is False


def test_normalize_openrouter_catalog_extracts_context_limits() -> None:
    """Context length and max output tokens are parsed from OpenRouter fields."""
    models = normalize_openrouter_catalog(
        {
            "data": [
                {
                    "id": "acme/full",
                    "name": "Full",
                    "context_length": 200000,
                    "top_provider": {"max_completion_tokens": 32768},
                },
                {
                    "id": "acme/fallback",
                    "name": "Fallback",
                    "top_provider": {
                        "context_length": 128000,
                        "max_completion_tokens": 8192,
                    },
                },
                {
                    "id": "acme/missing",
                    "name": "Missing",
                },
            ]
        }
    )
    assert len(models) == 3
    assert models[0].context_length == 200000
    assert models[0].max_output_tokens == 32768
    assert models[1].context_length == 128000
    assert models[1].max_output_tokens == 8192
    assert models[2].context_length == 0
    assert models[2].max_output_tokens == 0


def test_normalize_openrouter_catalog_coerces_invalid_limits() -> None:
    """Invalid limit values become 0; negatives are clamped."""
    models = normalize_openrouter_catalog(
        {
            "data": [
                {
                    "id": "acme/bad",
                    "name": "Bad",
                    "context_length": "nope",
                    "top_provider": {
                        "max_completion_tokens": -100,
                    },
                },
                {
                    "id": "acme/top-wins",
                    "name": "Top wins",
                    "context_length": 50000,
                    "top_provider": {"context_length": 99999},
                },
            ]
        }
    )
    assert models[0].context_length == 0
    assert models[0].max_output_tokens == 0
    assert models[1].context_length == 50000


def test_fetch_openrouter_models_happy_path() -> None:
    """GET /models is parsed into normalized catalog entries."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "acme/fast",
                        "name": "Fast",
                        "supported_parameters": ["tools"],
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    models = fetch_openrouter_models(api_key="test-key", client=client)
    assert [m.id for m in models] == ["acme/fast"]
    assert models[0].provider == "openrouter"


def test_fetch_openrouter_models_auth_error() -> None:
    """HTTP 401 surfaces as ProviderAuthError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="nope")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderAuthError):
        fetch_openrouter_models(api_key="bad", client=client)


def test_parse_model_ref_requires_a_known_provider_prefix() -> None:
    """Namespaced refs split on the first slash; others have no provider."""
    assert parse_model_ref("openrouter/openai/gpt-5") == (
        "openrouter",
        "openai/gpt-5",
    )
    assert parse_model_ref("chatgpt/gpt-5.5") == ("chatgpt", "gpt-5.5")
    assert parse_model_ref("amazon-bedrock/us.anthropic.claude-sonnet-4-5") == (
        "amazon-bedrock",
        "us.anthropic.claude-sonnet-4-5",
    )
    assert parse_model_ref("openai/gpt-5") == ("", "")
    assert parse_model_ref("openrouter/") == ("", "")
    assert namespaced_model_id("openai/gpt-5") == ""
    assert namespaced_model_id(" openrouter/openai/gpt-5 ") == "openrouter/openai/gpt-5"


def test_bedrock_models_region_prefixing() -> None:
    """Bedrock catalog ids are region-resolved then namespaced."""
    models = bedrock_models("us-east-1")
    sonnet = next(model for model in models if "claude-sonnet-4-5" in model.id)
    expected = resolve_bedrock_model_id(
        "anthropic.claude-sonnet-4-5",
        "us-east-1",
    )
    assert sonnet.id == f"amazon-bedrock/{expected}"
    assert sonnet.provider == "amazon-bedrock"
    assert sonnet.supports_tools is True
    opus = next(model for model in models if "claude-opus-4-6" in model.id)
    opus_expected = resolve_bedrock_model_id(
        "anthropic.claude-opus-4-6-v1",
        "us-east-1",
    )
    assert opus.id == f"amazon-bedrock/{opus_expected}"
    assert opus.name == "Claude Opus 4.6"
    assert opus.context_length == 1_000_000
    assert opus.max_output_tokens == 128_000
    assert "xhigh" in opus.reasoning_efforts


@pytest.mark.django_db
def test_list_merged_provider_models_only_connected(
    organization, provider_account_factory, provider_account_user
) -> None:
    """Merged catalog includes only providers with stored accounts."""
    clear_models_cache()
    provider_account_factory(
        "chatgpt",
        access="a",
        refresh="r",
        expires=1,
    )

    models = list_merged_provider_models(
        organization_id=organization.id,
        user_id=provider_account_user.id,
    )
    providers = {model.provider for model in models}
    assert "chatgpt" in providers
    assert "openrouter" not in providers
    assert any(model.id == "chatgpt/gpt-5.6-sol" for model in models)
    clear_models_cache(str(organization.id))


@pytest.mark.django_db
def test_selected_account_catalog_merges_and_caches_models(
    organization, provider_account_factory, provider_account_user
) -> None:
    """OpenRouter live fetch and Bedrock static catalogs merge together."""
    clear_models_cache()
    provider_account_factory("openrouter", api_key="sk-live")
    provider_account_factory(
        "amazon-bedrock",
        access_key_id="a",
        secret_access_key="b",
        region="us-west-2",
        auth_method="access_keys",
    )
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-live"
        calls.append(request)
        return httpx.Response(
            200,
            json={"data": [{"id": "acme/fast", "name": "Fast"}]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        kwargs = {
            "organization_id": organization.id,
            "user_id": provider_account_user.id,
            "client": client,
        }
        models = list_merged_provider_models(**kwargs)
        assert list_merged_provider_models(**kwargs) == models
        assert len(calls) == 1
        clear_models_cache(str(organization.id))
        assert list_merged_provider_models(**kwargs) == models
        assert len(calls) == 2
    ids = {model.id for model in models}
    assert "openrouter/acme/fast" in ids
    assert any(model.id.startswith("amazon-bedrock/") for model in models)
    clear_models_cache(str(organization.id))
