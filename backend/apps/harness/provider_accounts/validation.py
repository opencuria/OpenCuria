"""Provider account fields and their provider-specific validation."""

from __future__ import annotations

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


def _normalize_openai_compatible_models(models: object) -> list[str]:
    """Trim and deduplicate manual model IDs, rejecting empty entries."""
    raw = models if isinstance(models, list) else []
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        item = str(entry or "").strip()
        if not item:
            raise ValueError("models must not contain empty entries")
        if item in seen:
            continue
        seen.add(item)
        cleaned.append(item)
    return cleaned


def validate_credentials(
    provider: str,
    payload: dict[str, Any],
    existing: ProviderConnection | None,
    config: dict[str, Any],
    secrets: dict[str, Any],
) -> None:
    """Validate provider-specific fields while accepting partial updates."""
    allowed = provider_private_hosts()
    if provider == "openrouter":
        config["base_url"] = validate_base_url(
            str(config.get("base_url") or DEFAULT_BASE_URL), private_hosts=allowed
        )
    if provider == "openai-compatible":
        if not config.get("base_url") and existing is not None:
            config["base_url"] = str((existing.config or {}).get("base_url") or "")
        if not config.get("base_url"):
            raise ValueError("base_url is required")
        config["base_url"] = validate_base_url(
            str(config["base_url"]), private_hosts=allowed
        )
        if not isinstance(config.get("models", []), list):
            raise ValueError("models must be a list")
        config["models"] = _normalize_openai_compatible_models(config.get("models", []))
    if provider in ("openrouter", "openai-compatible") and existing is not None:
        # Stored keys are write-only: never send one to a new destination
        # unless the caller enters it again.
        previous = str((existing.config or {}).get("base_url") or "")
        moved = config.get("base_url") and config["base_url"] != (
            previous.strip().rstrip("/")
        )
        if (
            moved
            and secrets.get("api_key")
            and not str(payload.get("api_key") or "").strip()
        ):
            raise ValueError("api_key is required when base_url changes")
    if provider == "claude-agent":
        auth_type = str(config.get("auth_type") or "api_token")
        if auth_type not in {"api_token", "subscription_token"}:
            raise ValueError("auth_type must be api_token or subscription_token")
        if (
            existing is not None
            and existing.auth_type != auth_type
            and not str(payload.get("token") or "").strip()
        ):
            raise ValueError("A token is required when changing auth_type")
        config["auth_type"] = auth_type
        token = secrets.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("token is required")
        if len(token) > 8192 or any(char.isspace() or ord(char) < 32 for char in token):
            raise ValueError(
                "token must be at most 8192 characters without "
                "whitespace or control characters"
            )
        return
    if provider == "amazon-bedrock":
        config["region"] = str(config.get("region") or "us-east-1")
        auth_method = str(payload.get("auth_method") or config.get("auth_method") or "")
        if auth_method and auth_method not in {"access_keys", "bearer"}:
            raise ValueError("auth_method must be 'access_keys' or 'bearer'")
        if auth_method:
            config["auth_method"] = auth_method
        has_bearer = bool(secrets.get("bearer_token"))
        has_sigv4 = bool(
            secrets.get("access_key_id") and secrets.get("secret_access_key")
        )
        if auth_method == "bearer":
            for key in ("access_key_id", "secret_access_key", "session_token"):
                secrets.pop(key, None)
        elif auth_method == "access_keys":
            secrets.pop("bearer_token", None)
        if auth_method == "bearer" and not has_bearer:
            raise ValueError("bearer_token is required for bearer auth")
        if auth_method == "access_keys" and not has_sigv4:
            raise ValueError(
                "access_key_id and secret_access_key are required for access_keys auth"
            )
        if existing is None and not (has_bearer or has_sigv4):
            raise ValueError(
                "Provide bearer_token or both access_key_id and secret_access_key"
            )
        return
    for field in SECRET_FIELDS[provider]:
        if field in {"expires", "account_id", "residency"}:
            continue
        if not secrets.get(field) and existing is None:
            if provider == "openai-compatible" and field == "api_key":
                continue
            raise ValueError(f"{field} is required")
