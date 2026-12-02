"""Normalize and validate plugin, skill, MCP server and requirement payloads."""

from __future__ import annotations

import re
import shlex
import uuid

from django.utils.text import slugify

from apps.credentials.oauth.metadata import validate_oauth_server_url
from apps.plugins.models import PluginTransport
from apps.plugins.services.skill_documents import (
    MAX_DESCRIPTION_LEN,
    default_description,
    parse_skill_markdown,
)
from common.exceptions import ConflictError

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_KEY_RE = re.compile(r"^[a-z0-9_]+(?:[a-z0-9_-]*[a-z0-9_])?$", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\{\{\s*credential\.([A-Za-z0-9_.-]{1,128})\s*\}\}")
_MAX_NAME_LEN = 255
_MAX_SLUG_LEN = 255
_MAX_BODY_LEN = 200_000
_MAX_COMMAND_LEN = 1024
_MAX_ARG_LEN = 1024
_MAX_ARGS_COUNT = 64
_MAX_MAPPING_ENTRIES = 64
_MAX_MAPPING_KEY_LEN = 256
_MAX_MAPPING_VALUE_LEN = 4096
_MAX_URL_LEN = 2048

#: Timeouts of user-defined MCP servers; users never configure them. Startup
#: covers a cold ``npx``/``uvx`` download inside the workspace; requests may
#: run long (browsers, builds) and the user can stop a run at any time.
DEFAULT_STARTUP_TIMEOUT_SECONDS = 60
DEFAULT_REQUEST_TIMEOUT_SECONDS = 600


def normalize_slug(value: str, *, field: str = "slug") -> str:
    """Normalize and validate a URL-safe slug."""
    normalized = slugify((value or "").strip())
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    if len(normalized) > _MAX_SLUG_LEN:
        raise ValueError(f"{field} must be at most {_MAX_SLUG_LEN} characters")
    if not _SLUG_RE.match(normalized):
        raise ValueError(f"{field} must be URL-safe (lowercase, digits, dashes)")
    return normalized


def normalize_requirement_key(value: str) -> str:
    """Validate a stable credential requirement key."""
    key = (value or "").strip()
    if not key:
        raise ValueError("Credential requirement key must not be empty")
    if len(key) > _MAX_SLUG_LEN:
        raise ValueError("Credential requirement key is too long")
    if not _KEY_RE.match(key):
        raise ValueError(
            "Credential requirement key must be a stable identifier "
            "(letters, digits, dashes, underscores)"
        )
    return key


def validate_name(value: str, *, field: str = "Name") -> str:
    """Validate a human-readable name."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field} must not be empty")
    if len(cleaned) > _MAX_NAME_LEN:
        raise ValueError(f"{field} must be at most {_MAX_NAME_LEN} characters")
    return cleaned


def validate_placeholder_mapping(mapping: dict, *, field: str) -> dict[str, str]:
    """Validate env/header mappings (literals or {{credential.KEY}})."""
    if not isinstance(mapping, dict):
        raise ValueError(f"{field} must be a mapping")
    if len(mapping) > _MAX_MAPPING_ENTRIES:
        raise ValueError(f"{field} must have at most {_MAX_MAPPING_ENTRIES} entries")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in mapping.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            raise ValueError(f"{field} keys and values must be strings")
        key = raw_key.strip()
        if not key or len(key) > _MAX_MAPPING_KEY_LEN:
            raise ValueError(f"{field} keys must be 1..{_MAX_MAPPING_KEY_LEN} chars")
        if len(raw_value) > _MAX_MAPPING_VALUE_LEN:
            raise ValueError(
                f"{field} value for '{key}' exceeds {_MAX_MAPPING_VALUE_LEN} characters"
            )
        # Values may be literals or contain {{credential.KEY}} placeholders;
        # reject other template syntax. A cheap guard: balanced braces only
        # appear via the credential placeholder pattern.
        stripped = PLACEHOLDER_RE.sub("", raw_value)
        if "{{" in stripped or "}}" in stripped:
            raise ValueError(
                f"{field} value for '{key}' contains an unsupported placeholder "
                "(only {{credential.KEY}} is allowed)"
            )
        cleaned[key] = raw_value
    return cleaned


def normalize_skill_payload(item: dict, index: int) -> dict:
    """Validate a nested skill payload.

    A body that starts with SKILL.md frontmatter fills an empty name or
    description from it; the frontmatter itself is not stored.
    """
    raw_body = item.get("body") or ""
    if not isinstance(raw_body, str):
        raise ValueError("Skill body must be text")
    document = parse_skill_markdown(raw_body)
    name = validate_name(
        (item.get("name") or "").strip() or document.name, field="Skill name"
    )
    slug = normalize_slug(item.get("slug") or name, field="Skill slug")
    body = document.body
    if not body.strip():
        raise ValueError("Skill body must not be empty")
    if len(body) > _MAX_BODY_LEN:
        raise ValueError(f"Skill body must be at most {_MAX_BODY_LEN} characters")
    description = item.get("description")
    if description is not None and not isinstance(description, str):
        raise ValueError("Skill description must be text")
    description = " ".join(
        ((description or "").strip() or document.description).split()
    ) or default_description(body)
    if len(description) > MAX_DESCRIPTION_LEN:
        raise ValueError(
            f"Skill description must be at most {MAX_DESCRIPTION_LEN} characters"
        )
    try:
        position = int(item.get("position", index))
    except (TypeError, ValueError):
        raise ValueError("Skill position must be an integer") from None
    if position < 0 or position > 10_000:
        raise ValueError("Skill position must be between 0 and 10000")
    return {
        "id": item.get("id") or None,
        "name": name,
        "slug": slug,
        "description": description,
        "body": body,
        "position": position,
    }


def split_command_line(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Split ``npx -y @acme/mcp`` into executable and arguments (no shell).

    A command without whitespace is returned unchanged. A command line plus
    separate ``args`` is ambiguous and rejected.
    """
    if not re.search(r"\s", command):
        return command, args
    if args:
        raise ValueError(
            "Put the whole command line into command, or the executable into "
            "command and its arguments into args"
        )
    try:
        parts = shlex.split(command, posix=True)
    except ValueError as exc:
        raise ValueError(f"MCP command line cannot be parsed: {exc}") from None
    if not parts:
        raise ValueError("MCP command is required for stdio transport")
    return parts[0], parts[1:]


def normalize_mcp_payload(item: dict) -> dict:
    """Validate a nested MCP server payload."""
    name = validate_name(item.get("name", ""), field="MCP server name")
    slug = normalize_slug(
        item.get("slug") or item.get("name", ""), field="MCP server slug"
    )
    transport = (item.get("transport") or "stdio").strip()
    # ``builtin`` is reserved for the seeded OpenCuria plugin.
    valid_transports = {
        c.value for c in PluginTransport if c is not PluginTransport.BUILTIN
    }
    if transport not in valid_transports:
        raise ValueError(f"MCP transport must be one of {sorted(valid_transports)}")

    command = item.get("command") or ""
    if not isinstance(command, str):
        raise ValueError("MCP command must be a string")
    command = command.strip()
    args = item.get("args") or []
    if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
        raise ValueError("MCP args must be a list of strings")
    if transport == PluginTransport.STDIO and command:
        command, args = split_command_line(command, list(args))
    if len(args) > _MAX_ARGS_COUNT:
        raise ValueError(f"MCP args must have at most {_MAX_ARGS_COUNT} entries")
    for arg in args:
        if len(arg) > _MAX_ARG_LEN:
            raise ValueError("MCP arg exceeds maximum length")
        if "\x00" in arg:
            raise ValueError("MCP args must not contain null bytes")

    auth_type = (item.get("auth_type") or "none").strip().lower()
    if auth_type not in {"none", "oauth"}:
        raise ValueError("MCP auth_type must be 'none' or 'oauth'")
    oauth_requirement_key = (item.get("oauth_requirement_key") or "").strip()
    if auth_type == "oauth":
        if transport == PluginTransport.STDIO:
            raise ValueError("OAuth is only supported for HTTP MCP servers")
        if not oauth_requirement_key:
            raise ValueError("OAuth MCP servers require oauth_requirement_key")
        if "authorization" in {str(k).lower() for k in (item.get("headers") or {})}:
            raise ValueError("OAuth Authorization header is managed by the server")
    elif oauth_requirement_key:
        raise ValueError("oauth_requirement_key requires auth_type='oauth'")

    url = item.get("url") or ""
    if not isinstance(url, str):
        raise ValueError("MCP url must be a string")
    url = url.strip()
    cwd = item.get("cwd") or "/workspace"
    if not isinstance(cwd, str) or not cwd.strip():
        raise ValueError("MCP cwd must not be empty")
    cwd = cwd.strip()
    if len(cwd) > _MAX_COMMAND_LEN or "\x00" in cwd:
        raise ValueError("MCP cwd is invalid")
    from apps.plugins.schemas import McpToolPolicy, PluginResources, RuntimeArtifact

    resources = PluginResources.model_validate(item.get("resources", {}))
    policy = McpToolPolicy.model_validate(item.get("tool_policy") or {})
    artifact = (
        RuntimeArtifact.model_validate(item["runtime_artifact"])
        if item.get("runtime_artifact")
        else None
    )
    if artifact and transport != PluginTransport.STDIO:
        raise ValueError("Runtime artifacts require stdio transport")
    if policy.on_run_end and policy.on_run_end not in policy.internal_tools:
        raise ValueError("The lifecycle tool must be declared internal")
    if set(policy.internal_tools) & set(policy.exposed_tools or []):
        raise ValueError("Internal tools cannot be exposed to the model")
    if policy.exclusive_input and resources.desktop is None:
        raise ValueError("Exclusive input requires a managed desktop")
    if policy.desktop_kind == "computeruse" and resources.desktop is None:
        raise ValueError("Computer-use tools require a managed desktop")
    env = validate_placeholder_mapping(item.get("env") or {}, field="MCP env")
    if resources.desktop is not None:
        if transport != PluginTransport.STDIO:
            raise ValueError("Managed desktop resources require stdio transport")
        if {"DISPLAY", "XAUTHORITY"} & env.keys():
            raise ValueError(
                "Managed desktop supplies DISPLAY and XAUTHORITY; remove these "
                "env entries or disable the managed desktop resource"
            )
    headers = validate_placeholder_mapping(
        item.get("headers") or {}, field="MCP headers"
    )

    try:
        startup_timeout = int(
            item.get("startup_timeout_seconds") or DEFAULT_STARTUP_TIMEOUT_SECONDS
        )
        request_timeout = int(
            item.get("request_timeout_seconds") or DEFAULT_REQUEST_TIMEOUT_SECONDS
        )
    except (TypeError, ValueError):
        raise ValueError("MCP timeouts must be integers") from None
    if not 1 <= startup_timeout <= 600:
        raise ValueError("startup_timeout_seconds must be between 1 and 600")
    if not 1 <= request_timeout <= 600:
        raise ValueError("request_timeout_seconds must be between 1 and 600")

    if transport == PluginTransport.STDIO:
        if not command:
            raise ValueError("MCP command is required for stdio transport")
        if len(command) > _MAX_COMMAND_LEN:
            raise ValueError("MCP command exceeds maximum length")
        if any(c in command for c in (" ", "\x00", "\n", ";", "|", "&", "$", "`")):
            raise ValueError(
                "MCP command must be a single executable "
                "(no shell metacharacters or arguments)"
            )
        if url:
            raise ValueError("MCP url must be empty for stdio transport")
    else:
        if not url or not re.match(r"^https?://", url, re.IGNORECASE):
            raise ValueError("MCP url must be an http(s) URL for http/sse transports")
        if len(url) > _MAX_URL_LEN:
            raise ValueError("MCP url exceeds maximum length")
        if command or args:
            raise ValueError("MCP command/args must be empty for http/sse transports")
        if auth_type == "oauth":
            url = validate_oauth_server_url(url)

    return {
        "id": item.get("id") or None,
        "name": name,
        "slug": slug,
        "transport": transport,
        "command": command,
        "args": list(args),
        "cwd": cwd,
        "env": env,
        "resources": resources.model_dump(exclude_none=True),
        "tool_policy": policy.model_dump(exclude_defaults=True),
        "runtime_artifact": artifact.model_dump() if artifact else {},
        "url": url,
        "headers": headers,
        "auth_type": auth_type,
        "oauth_requirement_key": oauth_requirement_key,
        "startup_timeout_seconds": startup_timeout,
        "request_timeout_seconds": request_timeout,
    }


def placeholder_keys(value: str) -> list[str]:
    """Return all ``{{credential.KEY}}`` keys referenced in *value*."""
    if not isinstance(value, str):
        return []
    return PLACEHOLDER_RE.findall(value)


def assert_unique_slugs(slugs: list[str], label: str) -> None:
    """Reject duplicate component slugs within one plugin."""
    seen: set[str] = set()
    for slug in slugs:
        if slug in seen:
            raise ConflictError(f"Duplicate {label} slug '{slug}'")
        seen.add(slug)


def validate_oauth_requirements(
    servers: list[dict],
    requirements: list[dict],
    *,
    organization_id: uuid.UUID,
) -> None:
    """Bind every OAuth server to a required MCP OAuth service with its URL."""
    by_key = {item["key"]: item for item in requirements}
    oauth_keys = set()
    for server in servers:
        if server.get("auth_type", "none") != "oauth":
            continue
        if server.get("transport") == "stdio":
            raise ValueError("OAuth is supported only on HTTP MCP transports")
        key = server.get("oauth_requirement_key", "")
        item = by_key.get(key)
        service = item.get("service") if item else None
        if (
            service is None
            or service.credential_type != "mcp_oauth"
            or not item.get("required", True)
        ):
            raise ValueError(
                f"OAuth server requirement '{key}' must reference a "
                "required MCP OAuth service"
            )
        endpoint = validate_oauth_server_url(server.get("url", ""))
        if service.oauth_server_url != endpoint:
            raise ValueError(
                "OAuth server URL must exactly match the credential service endpoint"
            )
        if service.organization_id not in {None, organization_id}:
            raise ValueError(
                "Credential service is not visible to the plugin organization"
            )
        oauth_keys.add(key)
    for item in requirements:
        if (
            item["service"].credential_type == "mcp_oauth"
            and item["key"] not in oauth_keys
        ):
            raise ValueError("MCP OAuth services may only be used by OAuth MCP servers")


def validate_no_oauth_placeholders(
    servers: list[dict], requirements: list[dict]
) -> None:
    """Keep OAuth grants out of env and header placeholders."""
    oauth_keys = {
        item["key"]
        for item in requirements
        if item["service"].credential_type == "mcp_oauth"
    }
    for server in servers:
        for mapping in (server.get("env") or {}, server.get("headers") or {}):
            for raw_value in mapping.values():
                if oauth_keys.intersection(PLACEHOLDER_RE.findall(raw_value)):
                    raise ValueError(
                        "MCP OAuth credentials cannot be used as plugin placeholders"
                    )
