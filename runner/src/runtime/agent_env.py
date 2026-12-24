"""Isolated agent environments: allow-listed variables, config roots, preamble."""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping
from typing import Literal

from .json_values import is_dict

ProcessProfile = Literal["agent", "helper"]

ISOLATED_AGENT_PATH = "/usr/local/bin:/usr/bin:/bin"
ISOLATED_AGENT_CONFIG_ROOT = "/workspace/.opencuria/harness/claude"

ISOLATED_CODEX_CONFIG_ROOT = "/workspace/.opencuria/harness/codex"
#: Mirrors ``artifacts.codex_artifact.VERSION``, which this lower layer cannot
#: import (and which runs standalone); a project test keeps the two equal.
CODEX_VERSION = "0.179.0"
ISOLATED_CODEX_PATH = (
    f"/opt/opencuria/runtimes/codex-agent/{CODEX_VERSION}/codex-path:"
    + ISOLATED_AGENT_PATH
)

ISOLATED_AGENT_ENV_MAX_SIZE = 256 * 1024

#: Appended to the isolated agent PATH inside Windows guests (MSYS2 Python).
WINDOWS_AGENT_PATH = (
    ":/c/Windows/System32:/c/Windows:/c/Windows/System32/Wbem"
    ":/c/Windows/System32/WindowsPowerShell/v1.0"
)

#: Machine-wide Windows variables an isolated agent keeps (never secrets).
#: Without them native programs misbehave, e.g. the shell creates
#: ``%SystemDrive%\ProgramData`` literally below the working directory.
WINDOWS_SYSTEM_ENV = (
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL",
    "PROCESSOR_REVISION",
    "NUMBER_OF_PROCESSORS",
    "COMPUTERNAME",
    "USERNAME",
    "USERDOMAIN",
    "TEMP",
    "TMP",
)

_AGENT_DESKTOP_ENV = {"DISPLAY": ":1", "XAUTHORITY": "/root/.Xauthority"}
_AGENT_AUTH_ENV = frozenset({"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"})

_AGENT_FIXED_ENV = {
    "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
    "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
    "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
    "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
    "DISABLE_UPDATES": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_FORK_SUBAGENT": "0",
    "CLAUDE_CODE_ENABLE_TASKS": "0",
}

_AGENT_FLAG_ENV = frozenset(
    {
        "DISABLE_AUTOUPDATER",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC",
        "ENABLE_CLAUDEAI_MCP_SERVERS",
        "CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
        "DISABLE_UPDATES",
        "DISABLE_TELEMETRY",
        "DISABLE_ERROR_REPORTING",
    }
)

_AGENT_LIMIT_ENV = frozenset(
    {
        "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
        "MAX_CONCURRENT_SUBAGENTS",
    }
)

_AGENT_CONFIG_SESSION_RE = re.compile(
    r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"[A-Za-z0-9_-]{1,40}-[0-9a-f]{12})"
)

_AGENT_CONFIG_RESUME_RE = re.compile(r"resume-[0-9a-f]{16}")
_AGENT_ENV_ALLOWLIST = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_AGENT_SDK_VERSION",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS",
        "DISABLE_UPDATES",
        "DISABLE_AUTOUPDATER",
        "DISABLE_TELEMETRY",
        "DISABLE_ERROR_REPORTING",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
        "CLAUDE_CODE_FORK_SUBAGENT",
        "CLAUDE_CODE_ENABLE_TASKS",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC",
        "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
        "MAX_CONCURRENT_SUBAGENTS",
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
        "ENABLE_CLAUDEAI_MCP_SERVERS",
        "CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING",
    }
)


def validate_config_root(config_root: object) -> str:
    """Require a clean absolute root; production callers use the fixed root."""
    if (
        not isinstance(config_root, str)
        or not config_root.startswith("/")
        or "\x00" in config_root
        or any(part in {"", ".", ".."} for part in config_root.split("/")[1:])
        or not all(
            char.isascii() and (char.isalnum() or char in "/_.-")
            for char in config_root
        )
    ):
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
        or not _AGENT_CONFIG_SESSION_RE.fullmatch(parts[0])
        or parts[1] != "config"
        or (len(parts) == 3 and not _AGENT_CONFIG_RESUME_RE.fullmatch(parts[2]))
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
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", session):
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
    desktop_keys = set(explicit) & _AGENT_DESKTOP_ENV.keys()
    if desktop_keys and (
        desktop_keys != _AGENT_DESKTOP_ENV.keys()
        or any(explicit[key] != value for key, value in _AGENT_DESKTOP_ENV.items())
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
    if set(explicit) - {"CODEX_HOME", "OPENCURIA_CODEX_API_KEY", *_AGENT_DESKTOP_ENV}:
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
    if set(explicit) - (_AGENT_ENV_ALLOWLIST | _AGENT_DESKTOP_ENV.keys()):
        raise ValueError("Unsupported environment variable for isolated agent")
    values: dict[str, str] = {}
    for key, value in explicit.items():
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", key):
            raise ValueError("Invalid isolated agent environment")
        values[key] = _env_value(value)
    auth_keys = set(values) & _AGENT_AUTH_ENV
    if len(auth_keys) != 1:
        raise ValueError("Exactly one Claude authentication variable is required")
    if any(not values[key].strip() for key in auth_keys):
        raise ValueError("Claude authentication value must not be empty")
    if "CLAUDE_CONFIG_DIR" not in values:
        raise ValueError("Claude config directory is required")
    _validate_agent_config_dir(values["CLAUDE_CONFIG_DIR"], config_root)
    if any(values.get(key) != value for key, value in _AGENT_FIXED_ENV.items()):
        raise ValueError("Invalid fixed Claude SDK environment")
    _check_claude_settings(values)
    return values


def _check_claude_settings(values: dict[str, str]) -> None:
    """Feature flags are 0 or 1; agent limits are small integers."""
    for key, value in values.items():
        if (
            key in _AGENT_FLAG_ENV
            and key not in _AGENT_FIXED_ENV
            and value not in {"0", "1"}
        ):
            raise ValueError("Invalid Claude feature flag")
        if key in _AGENT_LIMIT_ENV and (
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
    if len(payload) > ISOLATED_AGENT_ENV_MAX_SIZE:
        raise ValueError("Isolated agent environment is too large")
    return struct.pack("!I", len(payload)) + payload
