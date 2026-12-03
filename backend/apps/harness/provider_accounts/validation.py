"""Provider account fields and their provider-specific validation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from apps.harness.models.provider_accounts import ProviderConnection, ProviderType
from apps.harness.providers.openai_compatible import validate_base_url
from apps.harness.providers.openrouter import DEFAULT_BASE_URL

CLAUDE_AGENT = "claude-agent"
SUPPORTED_PROVIDERS = (*ProviderType.values, CLAUDE_AGENT)
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "openrouter": ("api_key",),
    "chatgpt": ("access", "refresh", "expires", "account_id", "residency"),
    "amazon-bedrock": (
        "access_key_id",
        "secret_access_key",
        "session_token",
        "bearer_token",
    ),
    "openai-compatible": ("api_key",),
    CLAUDE_AGENT: ("token",),
}
CONFIG_FIELDS: dict[str, tuple[str, ...]] = {
    "openrouter": ("base_url",),
    "chatgpt": (),
    "amazon-bedrock": ("region", "auth_method"),
    "openai-compatible": ("base_url", "models"),
    CLAUDE_AGENT: ("auth_type",),
}


def provider_private_hosts() -> frozenset[str]:
    """Private hosts the operator allows as provider base URLs (egress policy)."""
    return frozenset(getattr(settings, "PROVIDER_PRIVATE_HOSTS", ()) or ())


def _normalize_openai_compatible_models(models: list[object]) -> list[str]:
    """Trim and deduplicate manual model IDs, rejecting empty entries."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in models:
        item = str(entry or "").strip()
        if not item:
            raise ValueError("models must not contain empty entries")
        if item in seen:
            continue
        seen.add(item)
        cleaned.append(item)
    return cleaned


@dataclass(frozen=True)
class _CredentialDraft:
    """An account write under validation; validators normalize it in place."""

    provider: str
    payload: dict[str, Any]
    existing: ProviderConnection | None
    config: dict[str, Any]
    secrets: dict[str, Any]


def validate_credentials(
    provider: str,
    payload: dict[str, Any],
    existing: ProviderConnection | None,
    config: dict[str, Any],
    secrets: dict[str, Any],
) -> None:
    """Validate provider-specific fields while accepting partial updates.

    Normalizes *config* and *secrets* in place.
    """
    draft = _CredentialDraft(provider, payload, existing, config, secrets)
    _VALIDATORS.get(provider, _require_secrets)(draft)


def _validate_openrouter(draft: _CredentialDraft) -> None:
    draft.config["base_url"] = validate_base_url(
        str(draft.config.get("base_url") or DEFAULT_BASE_URL),
        private_hosts=provider_private_hosts(),
    )
    _require_key_for_moved_base_url(draft)
    _require_secrets(draft)


def _validate_openai_compatible(draft: _CredentialDraft) -> None:
    config = draft.config
    if not config.get("base_url") and draft.existing is not None:
        config["base_url"] = str((draft.existing.config or {}).get("base_url") or "")
    if not config.get("base_url"):
        raise ValueError("base_url is required")
    config["base_url"] = validate_base_url(
        str(config["base_url"]), private_hosts=provider_private_hosts()
    )
    match config.get("models", []):
        case list() as models:
            config["models"] = _normalize_openai_compatible_models(models)
        case _:
            raise ValueError("models must be a list")
    _require_key_for_moved_base_url(draft)
    _require_secrets(draft)


def _require_key_for_moved_base_url(draft: _CredentialDraft) -> None:
    """Never send a stored key to a new destination unless entered again.

    Stored keys are write-only.
    """
    if draft.existing is None:
        return
    previous = str((draft.existing.config or {}).get("base_url") or "")
    base_url = draft.config.get("base_url")
    moved = base_url and base_url != previous.strip().rstrip("/")
    if (
        moved
        and draft.secrets.get("api_key")
        and not str(draft.payload.get("api_key") or "").strip()
    ):
        raise ValueError("api_key is required when base_url changes")


def _validate_claude_agent(draft: _CredentialDraft) -> None:
    auth_type = str(draft.config.get("auth_type") or "api_token")
    if auth_type not in {"api_token", "subscription_token"}:
        raise ValueError("auth_type must be api_token or subscription_token")
    if (
        draft.existing is not None
        and draft.existing.auth_type != auth_type
        and not str(draft.payload.get("token") or "").strip()
    ):
        raise ValueError("A token is required when changing auth_type")
    draft.config["auth_type"] = auth_type
    token = draft.secrets.get("token")
    token = token if isinstance(token, str) else ""
    if not token:
        raise ValueError("token is required")
    if len(token) > 8192 or any(char.isspace() or ord(char) < 32 for char in token):
        raise ValueError(
            "token must be at most 8192 characters without "
            "whitespace or control characters"
        )


def _validate_bedrock(draft: _CredentialDraft) -> None:
    config, secrets = draft.config, draft.secrets
    config["region"] = str(config.get("region") or "us-east-1")
    auth_method = str(
        draft.payload.get("auth_method") or config.get("auth_method") or ""
    )
    if auth_method and auth_method not in {"access_keys", "bearer"}:
        raise ValueError("auth_method must be 'access_keys' or 'bearer'")
    if auth_method:
        config["auth_method"] = auth_method
    has_bearer = bool(secrets.get("bearer_token"))
    has_sigv4 = bool(secrets.get("access_key_id") and secrets.get("secret_access_key"))
    # The chosen method's fields win; the other method's secrets are dropped.
    for key in _BEDROCK_DROPPED_SECRETS.get(auth_method, ()):
        secrets.pop(key, None)
    if auth_method == "bearer" and not has_bearer:
        raise ValueError("bearer_token is required for bearer auth")
    if auth_method == "access_keys" and not has_sigv4:
        raise ValueError(
            "access_key_id and secret_access_key are required for access_keys auth"
        )
    if draft.existing is None and not (has_bearer or has_sigv4):
        raise ValueError(
            "Provide bearer_token or both access_key_id and secret_access_key"
        )


def _require_secrets(draft: _CredentialDraft) -> None:
    """Require every mandatory secret field when an account is created."""
    if draft.existing is not None:
        return
    for field in SECRET_FIELDS[draft.provider]:
        if field in _OPTIONAL_SECRET_FIELDS:
            continue
        if draft.provider == "openai-compatible" and field == "api_key":
            continue
        if not draft.secrets.get(field):
            raise ValueError(f"{field} is required")


#: Secrets a new account may lack (ChatGPT token metadata).
_OPTIONAL_SECRET_FIELDS = frozenset({"expires", "account_id", "residency"})
_BEDROCK_DROPPED_SECRETS: dict[str, tuple[str, ...]] = {
    "bearer": ("access_key_id", "secret_access_key", "session_token"),
    "access_keys": ("bearer_token",),
}
_VALIDATORS: dict[str, Callable[[_CredentialDraft], None]] = {
    "openrouter": _validate_openrouter,
    "openai-compatible": _validate_openai_compatible,
    CLAUDE_AGENT: _validate_claude_agent,
    "amazon-bedrock": _validate_bedrock,
}
