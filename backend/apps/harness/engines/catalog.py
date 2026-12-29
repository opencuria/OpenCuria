"""Claude Code engine identifiers, model catalog, and validation helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from claude_agent_sdk.types import EffortLevel

from apps.harness.providers.models_catalog import ProviderModel

from .codex.catalog import DEFAULT_CODEX_EFFORT, DEFAULT_CODEX_MODEL

ENGINE_IDS = ("native", "claude", "codex")
CLAUDE_AGENT_SDK_VERSION = "0.2.201"
CLAUDE_CODE_CLI_VERSION = "2.1.354"
DEFAULT_CLAUDE_MODEL = "sonnet"
DEFAULT_CLAUDE_EFFORT = "high"
# Ultracode is a Claude Code session setting, not a model effort: the CLI's
# ``--effort ultracode`` turns on dynamic workflow orchestration and runs the
# model at ``xhigh``. It is offered as the last step so one picker covers it.
CLAUDE_ULTRACODE_EFFORT = "ultracode"
CLAUDE_ULTRACODE_MODEL_EFFORT: EffortLevel = "xhigh"
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max", CLAUDE_ULTRACODE_EFFORT)

# Pass SDK aliases through unchanged so Claude Code selects its current model
# alias rather than pinning a stale model version in OpenCuria.
CLAUDE_MODEL_ALIASES: dict[str, str] = {
    "sonnet": "sonnet",
    "opus": "opus",
    "fable": "fable",
    "haiku": "haiku",
}
_CLAUDE_MODEL_PATTERN = re.compile(
    r"^claude-(?:sonnet|opus|fable|haiku)-\d+(?:-\d+)*(?:-\d{8})?$"
)


@dataclass(frozen=True)
class ClaudeModelSpec:
    """Static capability information for one selectable Claude model."""

    id: str
    name: str
    context_length: int
    max_output_tokens: int

    def to_provider_model(self) -> ProviderModel:
        """Expose a Claude entry using the shared model-picker data shape."""
        return ProviderModel(
            id=self.id,
            name=self.name,
            reasoning_efforts=CLAUDE_EFFORTS,
            default_effort=DEFAULT_CLAUDE_EFFORT,
            supports_tools=True,
            context_length=self.context_length,
            max_output_tokens=self.max_output_tokens,
            provider="claude",
        )


# First-party defaults for the aliases resolved by the pinned CLI 2.1.354:
# Sonnet/Opus 5.6, Haiku 5.5 and Fable 5.2, each with a 1M window and 128K output.
CLAUDE_MODELS: tuple[ClaudeModelSpec, ...] = (
    ClaudeModelSpec("sonnet", "Claude Sonnet", 1_000_000, 128_000),
    ClaudeModelSpec("opus", "Claude Opus", 1_000_000, 128_000),
    ClaudeModelSpec("fable", "Claude Fable", 1_000_000, 128_000),
    ClaudeModelSpec("haiku", "Claude Haiku", 1_000_000, 128_000),
)


def list_engines(
    *, claude_connected: bool, codex_connected: bool = False
) -> list[dict[str, object]]:
    """Return the selectable harness engines with their connection state."""
    rows: list[dict[str, object]] = [
        {
            "id": "native",
            "name": "OpenCuria",
            "modes": ["build", "plan"],
            "connected": True,
            "default_model": None,
            "default_effort": None,
        },
        {
            "id": "claude",
            "name": "Claude Agent",
            "modes": ["build", "plan"],
            "connected": claude_connected,
            "default_model": DEFAULT_CLAUDE_MODEL,
            "default_effort": DEFAULT_CLAUDE_EFFORT,
        },
        {
            "id": "codex",
            "name": "Codex",
            "modes": ["build", "plan"],
            "connected": codex_connected,
            "default_model": DEFAULT_CODEX_MODEL,
            "default_effort": DEFAULT_CODEX_EFFORT,
        },
    ]
    return [row for row in rows if row["id"] in ENGINE_IDS]


def list_claude_models() -> list[ProviderModel]:
    """Return the Claude engine's models, isolated from provider adapters."""
    return [spec.to_provider_model() for spec in CLAUDE_MODELS]


def normalize_claude_model(value: str | None) -> str:
    """Validate an alias or constrained Claude SDK model ID.

    Provider-qualified IDs and arbitrary strings are rejected; this catalog is
    for the Claude harness engine, not the provider-adapter registry.
    """
    if value is None:
        model = DEFAULT_CLAUDE_MODEL
    else:
        model = value.strip().lower()
        if not model:
            raise ValueError("Claude model must not be empty")
    if model in CLAUDE_MODEL_ALIASES:
        return model
    if _CLAUDE_MODEL_PATTERN.fullmatch(model):
        return model
    raise ValueError(f"Invalid Claude model {value!r}")


def resolve_claude_sdk_model(value: str | None) -> str:
    """Return the SDK's accepted model name for an alias or explicit ID."""
    model = normalize_claude_model(value)
    return CLAUDE_MODEL_ALIASES.get(model, model)


def normalize_claude_effort(value: str | None) -> str:
    """Normalize Claude reasoning effort and enforce the engine allowlist."""
    effort = DEFAULT_CLAUDE_EFFORT if value is None else value.strip().lower()
    if effort not in CLAUDE_EFFORTS:
        raise ValueError(f"Invalid Claude reasoning effort {value!r}")
    return effort


#: The model effort the CLI runs each engine effort at.
_CLAUDE_MODEL_EFFORTS: dict[str, EffortLevel] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
    CLAUDE_ULTRACODE_EFFORT: CLAUDE_ULTRACODE_MODEL_EFFORT,
}


def claude_model_effort(effort: str) -> EffortLevel:
    """Return the model effort the CLI runs a normalized engine effort at."""
    try:
        return _CLAUDE_MODEL_EFFORTS[effort]
    except KeyError:
        raise ValueError(f"Invalid Claude reasoning effort {effort!r}") from None
