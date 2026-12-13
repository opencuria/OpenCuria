"""Provider catalog protocol parsing, fetches and static capabilities.

These functions consume explicit protocol inputs and never authorize accounts
or resolve stored secrets. Account-aware discovery and caching belong to
``model_catalog_service``.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from .base import ProviderAuthError, ProviderResponseError, ProviderTimeoutError
from .bedrock_converse import DEFAULT_REGION, resolve_bedrock_model_id
from .egress import (
    MAX_CATALOG_BYTES,
    provider_sync_client,
    read_error_text_sync,
    read_limited_sync,
)
from .openrouter import DEFAULT_BASE_URL

if TYPE_CHECKING:
    from .egress import SyncHttpClient

MODELS_PATH = "/models"
FETCH_TIMEOUT_SECONDS = 30.0

# Known OpenRouter effort tokens (plus empty = provider default).
ALLOWED_REASONING_EFFORTS = frozenset(
    {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
)


def _coerce_nonneg_int(value: object) -> int:
    """Coerce *value* to a non-negative int; return 0 when invalid."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str):
        value = value.strip()
    if not isinstance(value, (int, str)):
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        return 0


@dataclass(frozen=True)
class ProviderModel:
    """Normalized catalog entry for the composer model picker."""

    id: str
    name: str
    reasoning_efforts: tuple[str, ...]
    default_effort: str
    supports_tools: bool
    context_length: int = 0
    max_output_tokens: int = 0
    provider: str = "openrouter"


def normalize_reasoning_effort(value: str | None) -> str:
    """Return a stored effort token, or ``""`` when unset.

    Raises:
        ValueError: If *value* is not a known effort token.
    """
    stripped = (value or "").strip().lower()
    if not stripped:
        return ""
    if stripped not in ALLOWED_REASONING_EFFORTS:
        raise ValueError(f"Invalid reasoning_effort {value!r}")
    return stripped


def normalize_openrouter_model(raw: object) -> ProviderModel | None:
    """Map one OpenRouter ``/models`` object to :class:`ProviderModel`."""
    if not isinstance(raw, dict):
        return None
    model_id = raw.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    name_raw = raw.get("name")
    name = name_raw.strip() if isinstance(name_raw, str) and name_raw.strip() else ""
    supported = raw.get("supported_parameters")
    supported_names = (
        {str(item) for item in supported} if isinstance(supported, list) else set()
    )
    efforts, default_effort = _reasoning_efforts(raw.get("reasoning"), supported_names)
    context_length, max_output_tokens = _token_limits(raw)
    return ProviderModel(
        id=model_id.strip(),
        name=name or model_id,
        reasoning_efforts=tuple(efforts),
        default_effort=default_effort,
        supports_tools="tools" in supported_names,
        context_length=context_length,
        max_output_tokens=max_output_tokens,
        provider="openrouter",
    )


def _reasoning_efforts(
    reasoning: object, supported_names: set[str]
) -> tuple[list[str], str]:
    """Return a model's effort tokens and its default effort ("" when none)."""
    efforts: list[str] = []
    default_effort = ""
    if isinstance(reasoning, dict):
        raw_efforts = reasoning.get("supported_efforts") or []
        if isinstance(raw_efforts, list):
            efforts = [
                token
                for item in raw_efforts
                if (token := str(item).strip().lower()) in ALLOWED_REASONING_EFFORTS
            ]
        raw_default = reasoning.get("default_effort")
        if isinstance(raw_default, str):
            candidate = raw_default.strip().lower()
            if candidate in ALLOWED_REASONING_EFFORTS:
                default_effort = candidate
    elif supported_names & {"reasoning", "reasoning_effort"}:
        efforts = ["low", "medium", "high"]
    if efforts and default_effort not in efforts:
        # An unknown or missing default falls back to medium, else the first.
        default_effort = (
            "medium" if not default_effort and "medium" in efforts else efforts[0]
        )
    return efforts, default_effort


def _token_limits(raw: dict[str, Any]) -> tuple[int, int]:
    """Return the context length and output token limit of a model object."""
    top_provider = raw.get("top_provider")
    top = top_provider if isinstance(top_provider, dict) else {}
    if "context_length" in raw:
        context_length = _coerce_nonneg_int(raw.get("context_length"))
    else:
        context_length = _coerce_nonneg_int(top.get("context_length"))
    return context_length, _coerce_nonneg_int(top.get("max_completion_tokens"))


def normalize_openrouter_catalog(payload: object) -> list[ProviderModel]:
    """Extract and normalize the ``data`` array from an OpenRouter catalog."""
    items: object
    if isinstance(payload, dict):
        items = payload.get("data", [])
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    if not isinstance(items, list):
        return []
    models: list[ProviderModel] = []
    seen: set[str] = set()
    for raw in items:
        model = normalize_openrouter_model(raw)
        if model is None or model.id in seen:
            continue
        seen.add(model.id)
        models.append(model)
    return models


def fetch_openrouter_models(
    *,
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    client: SyncHttpClient | None = None,
    private_hosts: Collection[str] = (),
) -> list[ProviderModel]:
    """GET ``{base_url}/models`` and return normalized catalog entries.

    Without *client* (tests), the request goes through the provider egress
    policy with the operator's *private_hosts*; the body is bounded
    (:mod:`.egress`).

    Raises:
        ProviderAuthError: On HTTP 401/403.
        ProviderTimeoutError: On network timeouts.
        ProviderResponseError: On other HTTP errors, malformed or oversized
            payloads and forbidden endpoints.
    """
    if not api_key:
        raise ValueError("api_key must not be empty")
    url = f"{base_url.rstrip('/')}{MODELS_PATH}"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with (
            provider_sync_client(
                base_url,
                provider="openrouter",
                http_timeout=FETCH_TIMEOUT_SECONDS,
                private_hosts=private_hosts,
                client=client,
            ) as http,
            http.stream("GET", url, headers=headers) as response,
        ):
            status = response.status_code
            if status in (401, 403):
                raise ProviderAuthError(
                    f"OpenRouter auth failed ({status})",
                    provider="openrouter",
                )
            if status >= 400:
                snippet = read_error_text_sync(response, 500)
                raise ProviderResponseError(
                    f"OpenRouter models error ({status}): {snippet}",
                    provider="openrouter",
                    status_code=status,
                )
            raw = read_limited_sync(
                response,
                MAX_CATALOG_BYTES,
                provider="openrouter",
                label="OpenRouter models",
            )
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError(
            f"OpenRouter models request timed out: {exc}",
            provider="openrouter",
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderResponseError(
            f"OpenRouter models request failed: {exc}",
            provider="openrouter",
        ) from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ProviderResponseError(
            "OpenRouter models response was not JSON",
            provider="openrouter",
        ) from exc
    return normalize_openrouter_catalog(payload)


_CHATGPT_MODEL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "gpt-5.6-sol",
        "name": "GPT-5.6 Sol",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-5.6-terra",
        "name": "GPT-5.6 Terra",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-5.6-luna",
        "name": "GPT-5.6 Luna",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-6-astra",
        "name": "GPT-6 Astra",
        "reasoning_efforts": ("low", "medium", "high", "xhigh", "max"),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-6-sol",
        "name": "GPT-6 Sol",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-6-luna",
        "name": "GPT-6 Luna",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "gpt-6.1-sol",
        "name": "GPT-6.1 Sol",
        "reasoning_efforts": (
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
        "default_effort": "medium",
        "context_length": 1_050_000,
        "max_output_tokens": 128_000,
    },
)


def chatgpt_models() -> list[ProviderModel]:
    """Return the static ChatGPT OAuth allowlist catalog."""
    models: list[ProviderModel] = []
    for spec in _CHATGPT_MODEL_SPECS:
        model_id = str(spec["id"])
        models.append(
            ProviderModel(
                id=f"chatgpt/{model_id}",
                name=str(spec["name"]),
                reasoning_efforts=tuple(spec["reasoning_efforts"]),
                default_effort=str(spec["default_effort"]),
                supports_tools=True,
                context_length=int(spec["context_length"]),
                max_output_tokens=int(spec["max_output_tokens"]),
                provider="chatgpt",
            )
        )
    return models


_BEDROCK_MODEL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "anthropic.claude-opus-4-6-v1",
        "name": "Claude Opus 4.6",
        "reasoning_efforts": ("low", "medium", "high", "xhigh"),
        "default_effort": "medium",
        "supports_tools": True,
        "context_length": 1_000_000,
        "max_output_tokens": 128_000,
    },
    {
        "id": "anthropic.claude-sonnet-4-5",
        "name": "Claude Sonnet 4.5",
        "reasoning_efforts": ("low", "medium", "high", "xhigh"),
        "default_effort": "medium",
        "supports_tools": True,
        "context_length": 200_000,
        "max_output_tokens": 64_000,
    },
    {
        "id": "anthropic.claude-opus-4-5",
        "name": "Claude Opus 4.5",
        "reasoning_efforts": ("low", "medium", "high", "xhigh"),
        "default_effort": "medium",
        "supports_tools": True,
        "context_length": 200_000,
        "max_output_tokens": 64_000,
    },
    {
        "id": "anthropic.claude-haiku-4-5",
        "name": "Claude Haiku 4.5",
        "reasoning_efforts": ("low", "medium", "high", "xhigh"),
        "default_effort": "medium",
        "supports_tools": True,
        "context_length": 200_000,
        "max_output_tokens": 64_000,
    },
    {
        "id": "amazon.nova-pro-v1:0",
        "name": "Amazon Nova Pro",
        "reasoning_efforts": (),
        "default_effort": "",
        "supports_tools": True,
        "context_length": 300_000,
        "max_output_tokens": 5_120,
    },
    {
        "id": "amazon.nova-lite-v1:0",
        "name": "Amazon Nova Lite",
        "reasoning_efforts": (),
        "default_effort": "",
        "supports_tools": True,
        "context_length": 300_000,
        "max_output_tokens": 5_120,
    },
    {
        "id": "amazon.nova-micro-v1:0",
        "name": "Amazon Nova Micro",
        "reasoning_efforts": (),
        "default_effort": "",
        "supports_tools": False,
        "context_length": 128_000,
        "max_output_tokens": 5_120,
    },
    {
        "id": "meta.llama3-3-70b-instruct-v1:0",
        "name": "Meta Llama 3.3 70B Instruct",
        "reasoning_efforts": (),
        "default_effort": "",
        "supports_tools": True,
        "context_length": 128_000,
        "max_output_tokens": 2_048,
    },
    {
        "id": "meta.llama3-2-90b-instruct-v1:0",
        "name": "Meta Llama 3.2 90B Instruct",
        "reasoning_efforts": (),
        "default_effort": "",
        "supports_tools": True,
        "context_length": 128_000,
        "max_output_tokens": 2_048,
    },
    {
        "id": "deepseek.r1-v1:0",
        "name": "DeepSeek R1",
        "reasoning_efforts": ("low", "medium", "high"),
        "default_effort": "medium",
        "supports_tools": False,
        "context_length": 128_000,
        "max_output_tokens": 32_768,
    },
)


def bedrock_models(region: str) -> list[ProviderModel]:
    """Return the curated Amazon Bedrock catalog for *region*."""
    resolved_region = region or DEFAULT_REGION
    models: list[ProviderModel] = []
    for spec in _BEDROCK_MODEL_SPECS:
        bare_id = str(spec["id"])
        resolved_id = resolve_bedrock_model_id(bare_id, resolved_region)
        models.append(
            ProviderModel(
                id=f"amazon-bedrock/{resolved_id}",
                name=str(spec["name"]),
                reasoning_efforts=tuple(spec["reasoning_efforts"]),
                default_effort=str(spec["default_effort"]),
                supports_tools=bool(spec["supports_tools"]),
                context_length=int(spec["context_length"]),
                max_output_tokens=int(spec["max_output_tokens"]),
                provider="amazon-bedrock",
            )
        )
    return models


def openai_compatible_models(model_ids: list[str]) -> list[ProviderModel]:
    """Return catalog entries for manually configured model ids.

    Endpoints without ``/models`` are listed by hand, so no network
    fetch happens here. Manually configured models are marked
    ``supports_tools=False`` with zero limits.
    """
    models: list[ProviderModel] = []
    seen: set[str] = set()
    for raw in model_ids:
        bare = str(raw or "").strip()
        if not bare or bare in seen:
            continue
        seen.add(bare)
        models.append(
            ProviderModel(
                id=f"openai-compatible/{bare}",
                name=bare,
                reasoning_efforts=(),
                default_effort="",
                supports_tools=False,
                context_length=0,
                max_output_tokens=0,
                provider="openai-compatible",
            )
        )
    return models
