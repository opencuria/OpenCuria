"""Pure pinned Codex process configuration; no credential values in arguments."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from .auth import CodexAuthConfiguration

#: One runtime setting, written as a TOML inline value.
TomlValue: TypeAlias = (
    str | int | float | bool | list["TomlValue"] | dict[str, "TomlValue"]
)
#: Dotted Codex configuration keys and their values.
CodexSettings: TypeAlias = dict[str, TomlValue]


def toml_value(value: TomlValue) -> str:
    """Serialize a bounded runtime setting to its TOML inline representation."""
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(json.dumps(k) + " = " + toml_value(v) for k, v in value.items())
            + " }"
        )
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(x) for x in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def config_file(settings: CodexSettings) -> str:
    """Return *settings* as the managed home's ``config.toml``."""
    return "\n".join(f"{key} = {toml_value(value)}" for key, value in settings.items())


def runtime_settings(
    auth: CodexAuthConfiguration,
    model: str,
    *,
    readonly: bool,
    native_plan: bool = True,
    native_shell: str = "/bin/sh",
) -> tuple[CodexSettings, str, str]:
    """Return authoritative pinned-CLI overrides and the provider wire model.

    *native_plan* offers Codex's own ``update_plan``; it is off in threads that
    still have OpenCuria's todo tool, so a chat never has both.
    Commands Codex spawns itself use the guest's native ``sh`` (an absolute
    Windows path on Windows guests). The module stays import-free so the
    runner can validate its output standalone.
    """
    provider = "openrouter" if auth.provider_id == "openrouter" else "openai"
    bare = model.split("/", 1)[1]
    # Official OpenRouter Codex guide requires ~ before the vendor/model slug.
    wire_model = "~" + bare if provider == "openrouter" else bare
    settings: CodexSettings = {
        "model": wire_model,
        "model_provider": provider,
        "approval_policy": "never",
        "sandbox_mode": "read-only" if readonly else "danger-full-access",
        "check_for_update_on_startup": False,
        "analytics.enabled": False,
        "feedback.enabled": False,
        "cli_auth_credentials_store": "ephemeral",
        "allow_symlinked_codex_home": False,
        # Memory is opt-in upstream; enable its native implementation. Other
        # capabilities (agents, search, MCP, plugins, images, skills) keep their
        # native defaults and workspace configuration.
        "features.memories": True,
        # Like Claude, OpenCuria's persistent question gate replaces the
        # UI-specific question tool. Native execution tools remain untouched.
        "tools.experimental_request_user_input.enabled": False,
        # Off by default upstream; its plan is the chat's todo list.
        "tools.update_plan.enabled": native_plan,
        "features.shell_tool": not readonly,
        # Models can require exec/wait even with optional code mode disabled.
        # The host executes their wrappers; managed tools still use OpenCuria's
        # dispatcher and native tools retain the thread's sandbox policy.
        "features.code_mode_host": True,
    }
    if provider == "openrouter":
        settings["model_providers.openrouter"] = {
            "name": "openrouter",
            "base_url": auth.base_url or "https://openrouter.ai/api/v1",
            "wire_api": "responses",
            "requires_openai_auth": False,
            "supports_websockets": False,
            "request_max_retries": 0,
            "stream_max_retries": 0,
            "auth": {
                "command": native_shell,
                "args": ["-c", 'printf %s "$OPENCURIA_CODEX_API_KEY"'],
                "timeout_ms": 5000,
            },
        }
    return settings, provider, wire_model


def runtime_argv(binary: str, settings: CodexSettings) -> list[str]:
    """Compact feature overrides to respect the runner's 64-argument ceiling.

    A single authoritative inline features table retains CLI precedence over
    project configuration without one pair of arguments for every feature.
    """
    features: dict[str, TomlValue] = {
        key.removeprefix("features."): value
        for key, value in settings.items()
        if key.startswith("features.")
    }
    overrides = {
        key: value for key, value in settings.items() if not key.startswith("features.")
    }
    overrides["features"] = features
    argv = [binary]
    for key, value in overrides.items():
        argv.extend(["-c", f"{key}={toml_value(value)}"])
    if len(argv) > 64 or any(len(part) > 4096 for part in argv):
        raise ValueError("Codex configuration exceeds managed process limits")
    return argv
