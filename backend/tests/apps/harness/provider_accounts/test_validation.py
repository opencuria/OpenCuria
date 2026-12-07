"""Tests for provider account fields and their provider-specific validation."""

from __future__ import annotations

from typing import Any

import pytest
from django.test import override_settings

from apps.harness.models.provider_accounts import ProviderConnection
from apps.harness.provider_accounts.validation import (
    CLAUDE_AGENT,
    CONFIG_FIELDS,
    SECRET_FIELDS,
    SUPPORTED_PROVIDERS,
    provider_private_hosts,
    validate_credentials,
)


def _existing(provider: str, **config: Any) -> ProviderConnection:
    return ProviderConnection(provider=provider, config=config)


def _validate(
    provider: str,
    *,
    payload: dict[str, Any] | None = None,
    existing: ProviderConnection | None = None,
    config: dict[str, Any] | None = None,
    secrets: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    config = {} if config is None else config
    secrets = {} if secrets is None else secrets
    validate_credentials(provider, payload or {}, existing, config, secrets)
    return config, secrets


@pytest.mark.parametrize(
    ("models", "expected"),
    [([], []), ([" alpha ", "beta", "alpha", 42], ["alpha", "beta", "42"])],
)
def test_account_normalizes_manual_models(
    models: list[object], expected: list[str]
) -> None:
    """Model IDs are trimmed, deduplicated in order, and stringified."""
    config = {"base_url": "https://provider.example/v1/", "models": models}
    validate_credentials("openai-compatible", {"models": models}, None, config, {})
    assert config == {"base_url": "https://provider.example/v1", "models": expected}


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({}, "base_url is required"),
        ({"base_url": "ftp://provider.example/v1"}, "base_url"),
        ({"base_url": "https://"}, "base_url"),
        ({"models": "model"}, "models must be a list"),
        ({"models": [""]}, "models must not contain empty entries"),
        ({"models": [None]}, "models must not contain empty entries"),
        ({"models": [False]}, "models must not contain empty entries"),
    ],
)
def test_account_rejects_invalid_configuration(
    config: dict[str, object], error: str
) -> None:
    """Invalid new account inputs keep their existing validation messages."""
    values = {"base_url": "https://provider.example/v1", **config}
    if not config:
        values = {}
    with pytest.raises(ValueError, match=error):
        validate_credentials("openai-compatible", config, None, values, {})


def test_every_supported_provider_declares_its_fields() -> None:
    assert set(SECRET_FIELDS) == set(CONFIG_FIELDS) == set(SUPPORTED_PROVIDERS)
    assert CLAUDE_AGENT in SUPPORTED_PROVIDERS


def test_private_hosts_come_from_the_operator_setting() -> None:
    with override_settings(PROVIDER_PRIVATE_HOSTS=["llm.internal"]):
        assert provider_private_hosts() == frozenset({"llm.internal"})
    with override_settings(PROVIDER_PRIVATE_HOSTS=None):
        assert provider_private_hosts() == frozenset()


def test_openrouter_defaults_its_base_url_and_needs_a_key_when_created() -> None:
    config, _ = _validate("openrouter", secrets={"api_key": "k"})
    assert config == {"base_url": "https://openrouter.ai/api/v1"}
    with pytest.raises(ValueError, match="api_key is required"):
        _validate("openrouter")
    config, _ = _validate("openrouter", existing=_existing("openrouter"))
    assert config["base_url"] == "https://openrouter.ai/api/v1"


def test_private_base_urls_need_the_operator_allowance() -> None:
    with pytest.raises(ValueError, match="private or local"):
        _validate("openrouter", config={"base_url": "http://10.1.2.3/v1"})
    with override_settings(PROVIDER_PRIVATE_HOSTS=["10.1.2.3"]):
        config, _ = _validate(
            "openrouter",
            config={"base_url": "http://10.1.2.3/v1/"},
            secrets={"api_key": "k"},
        )
    assert config["base_url"] == "http://10.1.2.3/v1"


def test_a_stored_key_never_follows_a_moved_base_url() -> None:
    existing = _existing("openrouter", base_url="https://old.example/v1/")
    with pytest.raises(ValueError, match="api_key is required when base_url changes"):
        _validate(
            "openrouter",
            existing=existing,
            config={"base_url": "https://new.example/v1"},
            secrets={"api_key": "stored"},
        )
    _validate(
        "openrouter",
        existing=existing,
        payload={"api_key": "entered"},
        config={"base_url": "https://new.example/v1"},
        secrets={"api_key": "entered"},
    )
    _validate(
        "openrouter",
        existing=existing,
        config={"base_url": "https://old.example/v1"},
        secrets={"api_key": "stored"},
    )


def test_openai_compatible_keeps_the_stored_base_url_and_needs_no_key() -> None:
    existing = _existing("openai-compatible", base_url="https://llm.example/v1")
    config, _ = _validate("openai-compatible", existing=existing, config={})
    assert config == {"base_url": "https://llm.example/v1", "models": []}
    created, _ = _validate(
        "openai-compatible", config={"base_url": "https://llm.example/v1"}
    )
    assert created["base_url"] == "https://llm.example/v1"


@pytest.mark.parametrize(
    ("config", "secrets", "message"),
    [
        ({"auth_type": "oauth"}, {"token": "t"}, "auth_type must be"),
        ({}, {}, "token is required"),
        ({}, {"token": 3}, "token is required"),
        ({}, {"token": "a b"}, "without whitespace"),
        ({}, {"token": "a\x01"}, "control characters"),
        ({}, {"token": "x" * 8193}, "at most 8192"),
    ],
)
def test_claude_agent_tokens_are_validated(
    config: dict[str, Any], secrets: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate(CLAUDE_AGENT, config=config, secrets=secrets)


def test_claude_agent_defaults_to_api_tokens() -> None:
    config, _ = _validate(CLAUDE_AGENT, secrets={"token": "x" * 8192})
    assert config == {"auth_type": "api_token"}


def test_changing_the_claude_auth_type_needs_a_new_token() -> None:
    existing = _existing(CLAUDE_AGENT, auth_type="api_token")
    switched = {"auth_type": "subscription_token"}
    with pytest.raises(ValueError, match="token is required when changing auth_type"):
        _validate(
            CLAUDE_AGENT,
            existing=existing,
            config=dict(switched),
            secrets={"token": "old"},
        )
    config, _ = _validate(
        CLAUDE_AGENT,
        existing=existing,
        payload={"token": "new"},
        config=dict(switched),
        secrets={"token": "new"},
    )
    assert config == switched
    kept, _ = _validate(
        CLAUDE_AGENT,
        existing=existing,
        config={"auth_type": "api_token"},
        secrets={"token": "old"},
    )
    assert kept == {"auth_type": "api_token"}


def test_bedrock_keeps_only_the_chosen_methods_secrets() -> None:
    both = {
        "access_key_id": "AKIA",
        "secret_access_key": "s",
        "session_token": "st",
        "bearer_token": "b",
    }
    config, secrets = _validate(
        "amazon-bedrock", payload={"auth_method": "bearer"}, secrets=dict(both)
    )
    assert config == {"region": "us-east-1", "auth_method": "bearer"}
    assert secrets == {"bearer_token": "b"}
    config, secrets = _validate(
        "amazon-bedrock",
        config={"region": "eu-west-1", "auth_method": "access_keys"},
        secrets=dict(both),
    )
    assert config == {"region": "eu-west-1", "auth_method": "access_keys"}
    assert set(secrets) == {"access_key_id", "secret_access_key", "session_token"}


def test_bedrock_without_a_method_keeps_what_was_given() -> None:
    config, secrets = _validate("amazon-bedrock", secrets={"bearer_token": "b"})
    assert config == {"region": "us-east-1"}
    assert secrets == {"bearer_token": "b"}


@pytest.mark.parametrize(
    ("payload", "secrets", "existing", "message"),
    [
        ({"auth_method": "iam"}, {"bearer_token": "b"}, None, "must be 'access_keys'"),
        ({"auth_method": "bearer"}, {"access_key_id": "a"}, None, "bearer_token is"),
        ({"auth_method": "access_keys"}, {"access_key_id": "a"}, None, "access_key_id"),
        ({}, {"access_key_id": "a"}, None, "Provide bearer_token or both"),
        (
            {"auth_method": "bearer"},
            {},
            _existing("amazon-bedrock"),
            "bearer_token is required",
        ),
    ],
)
def test_bedrock_refuses_incomplete_credentials(
    payload: dict[str, Any],
    secrets: dict[str, Any],
    existing: ProviderConnection | None,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate("amazon-bedrock", payload=payload, secrets=secrets, existing=existing)


def test_bedrock_updates_may_omit_secrets() -> None:
    _validate("amazon-bedrock", existing=_existing("amazon-bedrock"))


def test_chatgpt_accounts_need_tokens_but_not_their_metadata() -> None:
    _validate("chatgpt", secrets={"access": "a", "refresh": "r"})
    with pytest.raises(ValueError, match="refresh is required"):
        _validate("chatgpt", secrets={"access": "a"})
    _validate("chatgpt", existing=_existing("chatgpt"))
