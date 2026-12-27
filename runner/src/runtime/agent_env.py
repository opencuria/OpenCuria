"""Isolated agent environments: allow-listed variables, config roots, preamble."""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping
from typing import Literal

from .guest_agent_env import (
    AGENT_AUTH_ENV,
    AGENT_CONFIG_RESUME,
    AGENT_CONFIG_SESSION,
    AGENT_DESKTOP_ENV,
    AGENT_ENV_ALLOWLIST,
    AGENT_FIXED_ENV,
    AGENT_FLAG_ENV,
    AGENT_LIMIT_ENV,
    AGENT_SDK_VERSION,
    CODEX_CONFIG_SESSION,
    CODEX_ENV_ALLOWLIST,
    CONFIG_ROOT,
    ISOLATED_ENV_LIMIT,
)
from .json_values import is_dict

ProcessProfile = Literal["agent", "helper"]

ISOLATED_AGENT_CONFIG_ROOT = "/workspace/.opencuria/harness/claude"
ISOLATED_CODEX_CONFIG_ROOT = "/workspace/.opencuria/harness/codex"


def validate_config_root(config_root: object) -> str:
    """Require a clean absolute root; production callers use the fixed root."""
    if not isinstance(config_root, str) or not CONFIG_ROOT.fullmatch(config_root):
        raise ValueError("Invalid managed Claude config root")
    return config_root


def _validate_agent_config_dir(value: object, config_root: str) -> str:
    """Require the engine's absolute, session-scoped config directory."""
    config_root = validate_config_root(config_root)
    prefix = config_root.rstrip("/") + "/"
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError("Invalid Claude config directory")
    parts = value[len(prefix) :].split("/")
    if (
        len(parts) not in {2, 3}
        or not AGENT_CONFIG_SESSION.fullmatch(parts[0])
        or parts[1] != "config"
        or (len(parts) == 3 and not AGENT_CONFIG_RESUME.fullmatch(parts[2]))
    ):
        raise ValueError("Invalid Claude config directory")
    return value


def _config_root_for_env(
    env: Mapping[str, object] | None, config_root: str = ISOLATED_AGENT_CONFIG_ROOT
) -> str:
    """Require the explicit config dir to be below the runner-selected root."""
    config_root = validate_config_root(config_root)
    config_dir = (env or {}).get("CLAUDE_CONFIG_DIR")
    _validate_agent_config_dir(config_dir, config_root)
    return config_root


def isolated_agent_profile(
    env: Mapping[str, object] | None,
    config_root: str = ISOLATED_AGENT_CONFIG_ROOT,
    *,
    process_profile: ProcessProfile = "agent",
) -> tuple[str, str]:
    """Select a controlled profile from an explicit, validated config path."""
    if process_profile not in ("agent", "helper"):
        raise ValueError("Invalid process profile")
    if not isinstance(env, dict):
        raise TypeError("Invalid isolated agent environment")
    if process_profile == "helper":
        if env:
            raise ValueError("Helper processes require an empty environment")
        return "helper", validate_config_root(config_root)
    if "CODEX_HOME" in env:
        root = ISOLATED_CODEX_CONFIG_ROOT
        # A custom root is an internal test seam, not exposed through runtime RPC.
        if config_root != ISOLATED_AGENT_CONFIG_ROOT:
            root = config_root
        _validate_codex_config_dir(env["CODEX_HOME"], root)
        return "codex", root
    return "claude", _config_root_for_env(env, config_root)


def _validate_codex_config_dir(value: object, root: str) -> str:
    """Codex config is UUID-session scoped, with an optional safe resume suffix."""
    value = _validate_agent_config_dir(value, root)
    session = value[len(root.rstrip("/")) + 1 :].split("/")[0]
    if not CODEX_CONFIG_SESSION.fullmatch(session):
        raise ValueError("Invalid Codex config directory")
    return value


def isolated_agent_env(
    env: object,
    *,
    config_root: str = ISOLATED_AGENT_CONFIG_ROOT,
    process_profile: ProcessProfile = "agent",
) -> dict[str, str]:
    """Validate the engine's child environment without accepting HOME/PATH."""
    if process_profile not in ("agent", "helper"):
        raise ValueError("Invalid process profile")
    explicit = _explicit_env(env)
    desktop_keys = set(explicit) & AGENT_DESKTOP_ENV.keys()
    if desktop_keys and (
        desktop_keys != AGENT_DESKTOP_ENV.keys()
        or any(explicit[key] != value for key, value in AGENT_DESKTOP_ENV.items())
    ):
        raise ValueError("Invalid managed desktop environment")
    if process_profile == "helper":
        isolated_agent_profile(explicit, config_root, process_profile=process_profile)
        return {}
    if "CODEX_HOME" in explicit:
        return _codex_env(explicit, config_root)
    return _claude_env(explicit, config_root)


def _explicit_env(env: object) -> dict[str, object]:
    """Return a backend-supplied environment whose keys are all strings."""
    if env is None:
        return {}
    if not is_dict(env):
        raise TypeError("Invalid isolated agent environment")
    explicit: dict[str, object] = {}
    for key, value in env.items():
        if not isinstance(key, str):
            raise TypeError("Invalid isolated agent environment")
        explicit[key] = value
    return explicit


def _env_value(value: object) -> str:
    """Return a bounded, NUL-free string value or raise ``ValueError``."""
    if not isinstance(value, str) or len(value) > 8192 or "\x00" in value:
        raise ValueError("Invalid isolated agent environment")
    return value


def _codex_env(explicit: dict[str, object], config_root: str) -> dict[str, str]:
    """Validate a Codex child environment (config home and API key only)."""
    _, root = isolated_agent_profile(explicit, config_root)
    if set(explicit) - (CODEX_ENV_ALLOWLIST | AGENT_DESKTOP_ENV.keys()):
        raise ValueError("Unsupported environment variable for isolated agent")
    values = {key: _env_value(value) for key, value in explicit.items()}
    _validate_codex_config_dir(values["CODEX_HOME"], root)
    if (
        "OPENCURIA_CODEX_API_KEY" in values
        and not values["OPENCURIA_CODEX_API_KEY"].strip()
    ):
        raise ValueError("Codex authentication value must not be empty")
    return values


def _claude_env(explicit: dict[str, object], config_root: str) -> dict[str, str]:
    """Validate a Claude SDK child environment against its allowlist."""
    if set(explicit) - (AGENT_ENV_ALLOWLIST | AGENT_DESKTOP_ENV.keys()):
        raise ValueError("Unsupported environment variable for isolated agent")
    values: dict[str, str] = {}
    for key, value in explicit.items():
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", key):
            raise ValueError("Invalid isolated agent environment")
        values[key] = _env_value(value)
    auth_keys = set(values) & AGENT_AUTH_ENV
    if len(auth_keys) != 1:
        raise ValueError("Exactly one Claude authentication variable is required")
    if any(not values[key].strip() for key in auth_keys):
        raise ValueError("Claude authentication value must not be empty")
    if "CLAUDE_CONFIG_DIR" not in values:
        raise ValueError("Claude config directory is required")
    _validate_agent_config_dir(values["CLAUDE_CONFIG_DIR"], config_root)
    if any(values.get(key) != value for key, value in AGENT_FIXED_ENV.items()):
        raise ValueError("Invalid fixed Claude SDK environment")
    if not AGENT_SDK_VERSION.fullmatch(values.get("CLAUDE_AGENT_SDK_VERSION", "")):
        raise ValueError("Invalid Claude SDK version")
    _check_claude_settings(values)
    return values


def _check_claude_settings(values: dict[str, str]) -> None:
    """Feature flags are 0 or 1; agent limits are small integers."""
    for key, value in values.items():
        if key in AGENT_FLAG_ENV and value not in {"0", "1"}:
            raise ValueError("Invalid Claude feature flag")
        if key in AGENT_LIMIT_ENV and (
            not value.isdigit() or len(value) > 3 or int(value) > 128
        ):
            raise ValueError("Invalid Claude agent limit")


def isolated_agent_env_preamble(
    env: dict[str, str] | None,
    *,
    config_root: str = ISOLATED_AGENT_CONFIG_ROOT,
    process_profile: ProcessProfile = "agent",
) -> bytes:
    """Encode explicit credentials into a bounded, length-framed stdin payload."""
    payload = json.dumps(
        isolated_agent_env(
            env, config_root=config_root, process_profile=process_profile
        ),
        separators=(",", ":"),
    ).encode("utf-8")
    if len(payload) > ISOLATED_ENV_LIMIT:
        raise ValueError("Isolated agent environment is too large")
    return struct.pack("!I", len(payload)) + payload
