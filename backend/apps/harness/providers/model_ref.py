"""Namespaced model reference parsing for multi-provider harness runs."""

from __future__ import annotations

KNOWN_PROVIDERS = frozenset(
    {"openrouter", "chatgpt", "amazon-bedrock", "openai-compatible"}
)


def parse_model_ref(ref: str) -> tuple[str, str]:
    """Split a ``provider/model`` reference into ``(provider, bare_model_id)``.

    The first ``/`` is the provider boundary, e.g. ``openrouter/openai/gpt-5``
    → ``("openrouter", "openai/gpt-5")``. A reference without a known provider
    prefix or without a model id returns ``("", "")``.
    """
    provider, _, bare_id = (ref or "").strip().partition("/")
    if provider not in KNOWN_PROVIDERS or not bare_id:
        return "", ""
    return provider, bare_id


def namespaced_model_id(ref: str) -> str:
    """Return the canonical namespaced catalog id for *ref*, or ``""``."""
    provider, bare_id = parse_model_ref(ref)
    if not bare_id:
        return ""
    return f"{provider}/{bare_id}"
