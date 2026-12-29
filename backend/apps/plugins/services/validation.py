"""Normalize and validate plugin, skill, MCP server and requirement payloads."""

from __future__ import annotations

import re
import shlex
import uuid
from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict, TypeGuard

from django.utils.text import slugify
from typing_extensions import ReadOnly

from apps.credentials.models import CredentialService
from apps.credentials.oauth.metadata import validate_oauth_server_url
from apps.plugins.models import PluginTransport
from apps.plugins.repositories.skill_files import FileRow
from apps.plugins.schemas import (
    McpServerFields,
    McpToolPolicy,
    PluginResources,
    RuntimeArtifact,
    SkillExtras,
    SkillFields,
)
from apps.plugins.services.skill_documents import (
    MAX_ALLOWED_TOOLS_LEN,
    MAX_COMPATIBILITY_LEN,
    MAX_DESCRIPTION_LEN,
    MAX_LICENSE_LEN,
    MAX_METADATA_ENTRIES,
    MAX_METADATA_KEY_LEN,
    MAX_METADATA_VALUE_LEN,
    SkillDocument,
    default_description,
    parse_skill_markdown,
)
from apps.plugins.services.skill_folders import normalize_path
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
_SHELL_CHARACTERS = (" ", "\x00", "\n", ";", "|", "&", "$", "`")

#: Timeouts of user-defined MCP servers; users never configure them. Startup
#: covers a cold ``npx``/``uvx`` download inside the workspace; requests may
#: run long (browsers, builds) and the user can stop a run at any time.
DEFAULT_STARTUP_TIMEOUT_SECONDS = 60
DEFAULT_REQUEST_TIMEOUT_SECONDS = 600


class PayloadTypeError(ValueError):
    """A payload field has the wrong JSON type (invalid input, like ValueError)."""


#: A plugin component as a caller sent it (decoded JSON or a schema dump).
Payload = Mapping[str, object]
#: The id a client sends to keep a stored component (or None for a new one).
ComponentId = uuid.UUID | str | None


def _is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    """Whether *value* is a mapping; its keys and values are read as objects."""
    return isinstance(value, Mapping)


def _is_list(value: object) -> TypeGuard[Sequence[object]]:
    """Whether *value* is a (JSON) list; its items are read as objects."""
    return isinstance(value, list)


def is_payload(value: object) -> TypeGuard[Payload]:
    """Whether *value* is a payload: a mapping with text keys (a JSON object)."""
    return _is_mapping(value) and all(isinstance(key, str) for key in value)


class SkillValues(SkillFields, SkillExtras):
    """A validated skill, ready to store.

    ``files`` (paths normalized, blobs not yet checked) replace the stored
    files; absent, the stored files stay.
    """

    id: ComponentId
    files: NotRequired[list[FileRow]]


class McpServerValues(McpServerFields):
    """A validated MCP server definition, ready to store (no artifact: empty)."""

    id: ComponentId
    runtime_artifact: dict[str, object]
    startup_timeout_seconds: int
    request_timeout_seconds: int


class RequirementLink(TypedDict):
    """The key and credential service of one plugin requirement (read-only).

    Prepared requirements carry more fields; a missing ``required`` counts as
    required.
    """

    key: ReadOnly[str]
    service: ReadOnly[CredentialService]
    required: ReadOnly[NotRequired[bool]]


def _text(item: Payload, key: str, default: str = "") -> str:
    """Return a text field of a payload; missing or empty gives *default*."""
    value = item.get(key) or default
    return value if isinstance(value, str) else str(value)


def _component_id(item: Payload) -> ComponentId:
    value = item.get("id") or None
    if value is None or isinstance(value, uuid.UUID | str):
        return value
    return str(value)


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


def _mapping_entry(raw_key: object, raw_value: object, *, field: str) -> str:
    """Validate one env/header entry and return its stripped key."""
    if not isinstance(raw_key, str) or not isinstance(raw_value, str):
        raise PayloadTypeError(f"{field} keys and values must be strings")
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
    return key


def validate_placeholder_mapping(mapping: object, *, field: str) -> dict[str, str]:
    """Validate env/header mappings (literals or {{credential.KEY}})."""
    if not _is_mapping(mapping):
        raise PayloadTypeError(f"{field} must be a mapping")
    if len(mapping) > _MAX_MAPPING_ENTRIES:
        raise ValueError(f"{field} must have at most {_MAX_MAPPING_ENTRIES} entries")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in mapping.items():
        cleaned[_mapping_entry(raw_key, raw_value, field=field)] = str(raw_value)
    return cleaned


def _skill_description(item: Payload, fallback: str, body: str) -> str:
    description = item.get("description")
    if description is not None and not isinstance(description, str):
        raise PayloadTypeError("Skill description must be text")
    text = " ".join(((description or "").strip() or fallback).split())
    text = text or default_description(body)
    if len(text) > MAX_DESCRIPTION_LEN:
        raise ValueError(
            f"Skill description must be at most {MAX_DESCRIPTION_LEN} characters"
        )
    return text


def _skill_position(item: Payload, index: int) -> int:
    raw = item.get("position", index)
    try:
        position = int(raw) if isinstance(raw, int | float | str) else int(str(raw))
    except ValueError:
        raise ValueError("Skill position must be an integer") from None
    if position < 0 or position > 10_000:
        raise ValueError("Skill position must be between 0 and 10000")
    return position


def _optional_text(item: Payload, key: str, limit: int, fallback: str) -> str | None:
    """Return a frontmatter text field; None keeps the stored value."""
    value = item.get(key)
    if value is None:
        return fallback or None
    if not isinstance(value, str):
        raise PayloadTypeError(f"Skill {key.replace('_', ' ')} must be text")
    text = " ".join(value.split())
    if len(text) > limit:
        raise ValueError(f"Skill {key.replace('_', ' ')} is too long")
    return text


def _metadata(item: Payload, fallback: dict[str, str]) -> dict[str, str] | None:
    value = item.get("metadata")
    if value is None:
        return dict(fallback) if fallback else None
    if not _is_mapping(value) or len(value) > MAX_METADATA_ENTRIES:
        raise ValueError(
            f"Skill metadata must map at most {MAX_METADATA_ENTRIES} names to text"
        )
    metadata: dict[str, str] = {}
    for key, raw in value.items():
        name, text = str(key).strip(), str(raw).strip()
        if not name or len(name) > MAX_METADATA_KEY_LEN:
            raise ValueError("Skill metadata names must be short and not empty")
        if len(text) > MAX_METADATA_VALUE_LEN:
            raise ValueError("Skill metadata values must be at most 1024 characters")
        metadata[name] = text
    return metadata


def _source_url(item: Payload) -> str | None:
    value = _optional_text(item, "source_url", _MAX_URL_LEN, "")
    if value and not value.startswith("https://"):
        raise ValueError("Skill source URL must be an HTTPS URL")
    return value


def _skill_files(item: Payload) -> list[FileRow] | None:
    raw = item.get("files")
    if raw is None:
        return None
    if not _is_list(raw):
        raise PayloadTypeError("Skill files must be a list")
    files: list[FileRow] = []
    for entry in raw:
        if not is_payload(entry):
            raise PayloadTypeError("Skill files must be objects")
        sha = _text(entry, "sha256").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("Skill file sha256 must be a content hash")
        files.append(
            FileRow(
                path=normalize_path(_text(entry, "path")),
                sha256=sha,
                executable=bool(entry.get("executable")),
            )
        )
    return files


def _skill_extras(item: Payload, document: SkillDocument) -> SkillExtras:
    """Return the frontmatter fields given or read from a pasted SKILL.md."""
    extras = SkillExtras()
    license_text = _optional_text(item, "license", MAX_LICENSE_LEN, document.license)
    if license_text is not None:
        extras["license"] = license_text
    compatibility = _optional_text(
        item, "compatibility", MAX_COMPATIBILITY_LEN, document.compatibility
    )
    if compatibility is not None:
        extras["compatibility"] = compatibility
    allowed = _optional_text(
        item, "allowed_tools", MAX_ALLOWED_TOOLS_LEN, document.allowed_tools
    )
    if allowed is not None:
        extras["allowed_tools"] = allowed
    metadata = _metadata(item, document.metadata)
    if metadata is not None:
        extras["metadata"] = metadata
    source = _source_url(item)
    if source is not None:
        extras["source_url"] = source
    return extras


def normalize_skill_payload(item: Payload, index: int) -> SkillValues:
    """Validate a nested skill payload.

    A body that starts with SKILL.md frontmatter fills an empty name,
    description and other frontmatter fields from it; the frontmatter itself
    is not stored. File paths are normalized here; the folder rules (count,
    sizes, stored blobs) are checked when the skill is saved.
    """
    raw_body = item.get("body") or ""
    if not isinstance(raw_body, str):
        raise PayloadTypeError("Skill body must be text")
    document = parse_skill_markdown(raw_body)
    name = validate_name(
        _text(item, "name").strip() or document.name, field="Skill name"
    )
    slug = normalize_slug(_text(item, "slug") or name, field="Skill slug")
    body = document.body
    if not body.strip():
        raise ValueError("Skill body must not be empty")
    if len(body) > _MAX_BODY_LEN:
        raise ValueError(f"Skill body must be at most {_MAX_BODY_LEN} characters")
    values = SkillValues(
        id=_component_id(item),
        name=name,
        slug=slug,
        description=_skill_description(item, document.description, body),
        body=body,
        position=_skill_position(item, index),
        **_skill_extras(item, document),
    )
    files = _skill_files(item)
    if files is not None:
        values["files"] = files
    return values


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


def _transport(item: Payload) -> str:
    transport = _text(item, "transport", "stdio").strip()
    # ``builtin`` is reserved for the seeded OpenCuria plugin.
    valid_transports = {
        c.value for c in PluginTransport if c is not PluginTransport.BUILTIN
    }
    if transport not in valid_transports:
        raise ValueError(f"MCP transport must be one of {sorted(valid_transports)}")
    return transport


def _string_list(value: object) -> list[str]:
    """Return *value* as a list of strings, or raise."""
    if not _is_list(value):
        raise PayloadTypeError("MCP args must be a list of strings")
    strings = [item for item in value if isinstance(item, str)]
    if len(strings) != len(value):
        raise PayloadTypeError("MCP args must be a list of strings")
    return strings


def _command_and_args(item: Payload, transport: str) -> tuple[str, list[str]]:
    """Return the executable and its arguments (a stdio command line is split)."""
    command = item.get("command") or ""
    if not isinstance(command, str):
        raise PayloadTypeError("MCP command must be a string")
    command = command.strip()
    args = _string_list(item.get("args") or [])
    if transport == PluginTransport.STDIO.value and command:
        command, args = split_command_line(command, args)
    if len(args) > _MAX_ARGS_COUNT:
        raise ValueError(f"MCP args must have at most {_MAX_ARGS_COUNT} entries")
    for arg in args:
        if len(arg) > _MAX_ARG_LEN:
            raise ValueError("MCP arg exceeds maximum length")
        if "\x00" in arg:
            raise ValueError("MCP args must not contain null bytes")
    return command, args


def _header_names(item: Payload) -> set[str]:
    headers = item.get("headers")
    return {str(key).lower() for key in headers} if _is_mapping(headers) else set()


def _auth(item: Payload, transport: str) -> tuple[str, str]:
    """Return the auth type and the OAuth requirement key of a server."""
    auth_type = _text(item, "auth_type", "none").strip().lower()
    if auth_type not in {"none", "oauth"}:
        raise ValueError("MCP auth_type must be 'none' or 'oauth'")
    oauth_requirement_key = _text(item, "oauth_requirement_key").strip()
    if auth_type != "oauth":
        if oauth_requirement_key:
            raise ValueError("oauth_requirement_key requires auth_type='oauth'")
        return auth_type, oauth_requirement_key
    if transport == PluginTransport.STDIO.value:
        raise ValueError("OAuth is only supported for HTTP MCP servers")
    if not oauth_requirement_key:
        raise ValueError("OAuth MCP servers require oauth_requirement_key")
    if "authorization" in _header_names(item):
        raise ValueError("OAuth Authorization header is managed by the server")
    return auth_type, oauth_requirement_key


def _url(item: Payload) -> str:
    url = item.get("url") or ""
    if not isinstance(url, str):
        raise PayloadTypeError("MCP url must be a string")
    return url.strip()


def _cwd(item: Payload) -> str:
    cwd = item.get("cwd") or "/workspace"
    if not isinstance(cwd, str) or not cwd.strip():
        raise ValueError("MCP cwd must not be empty")
    cwd = cwd.strip()
    if len(cwd) > _MAX_COMMAND_LEN or "\x00" in cwd:
        raise ValueError("MCP cwd is invalid")
    return cwd


def _runtime(
    item: Payload, transport: str
) -> tuple[PluginResources, McpToolPolicy, RuntimeArtifact | None]:
    """Return the declared resources, tool policy and runtime artifact."""
    resources = PluginResources.model_validate(item.get("resources", {}))
    policy = McpToolPolicy.model_validate(item.get("tool_policy") or {})
    raw_artifact = item.get("runtime_artifact")
    artifact = RuntimeArtifact.model_validate(raw_artifact) if raw_artifact else None
    if artifact and transport != PluginTransport.STDIO.value:
        raise ValueError("Runtime artifacts require stdio transport")
    if policy.on_run_end and policy.on_run_end not in policy.internal_tools:
        raise ValueError("The lifecycle tool must be declared internal")
    if set(policy.internal_tools) & set(policy.exposed_tools or []):
        raise ValueError("Internal tools cannot be exposed to the model")
    if set(policy.hidden_tools) & set(policy.exposed_tools or []):
        raise ValueError("Hidden tools cannot be exposed to the model")
    if policy.exclusive_input and resources.desktop is None:
        raise ValueError("Exclusive input requires a managed desktop")
    if policy.shared_browser and resources.desktop is None:
        raise ValueError("The shared browser requires a managed desktop")
    if policy.desktop_kind == "computeruse" and resources.desktop is None:
        raise ValueError("Computer-use tools require a managed desktop")
    return resources, policy, artifact


def _env(item: Payload, resources: PluginResources, transport: str) -> dict[str, str]:
    env = validate_placeholder_mapping(item.get("env") or {}, field="MCP env")
    if resources.desktop is not None:
        if transport != PluginTransport.STDIO.value:
            raise ValueError("Managed desktop resources require stdio transport")
        if {"DISPLAY", "XAUTHORITY"} & env.keys():
            raise ValueError(
                "Managed desktop supplies DISPLAY and XAUTHORITY; remove these "
                "env entries or disable the managed desktop resource"
            )
    return env


def _timeout(item: Payload, key: str, default: int) -> int:
    raw = item.get(key) or default
    try:
        value = int(raw) if isinstance(raw, int | float | str) else int(str(raw))
    except ValueError:
        raise ValueError("MCP timeouts must be integers") from None
    if not 1 <= value <= 600:
        raise ValueError(f"{key} must be between 1 and 600")
    return value


def _check_stdio(command: str, url: str) -> None:
    if not command:
        raise ValueError("MCP command is required for stdio transport")
    if len(command) > _MAX_COMMAND_LEN:
        raise ValueError("MCP command exceeds maximum length")
    if any(c in command for c in _SHELL_CHARACTERS):
        raise ValueError(
            "MCP command must be a single executable "
            "(no shell metacharacters or arguments)"
        )
    if url:
        raise ValueError("MCP url must be empty for stdio transport")


def _checked_http_url(url: str, *, command: str, args: list[str], oauth: bool) -> str:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("MCP url must be an http(s) URL for http/sse transports")
    if len(url) > _MAX_URL_LEN:
        raise ValueError("MCP url exceeds maximum length")
    if command or args:
        raise ValueError("MCP command/args must be empty for http/sse transports")
    return validate_oauth_server_url(url) if oauth else url


def normalize_mcp_payload(item: Payload) -> McpServerValues:
    """Validate a nested MCP server payload."""
    name = validate_name(_text(item, "name"), field="MCP server name")
    slug = normalize_slug(
        _text(item, "slug") or _text(item, "name"), field="MCP server slug"
    )
    transport = _transport(item)
    command, args = _command_and_args(item, transport)
    auth_type, oauth_requirement_key = _auth(item, transport)
    url = _url(item)
    cwd = _cwd(item)
    resources, policy, artifact = _runtime(item, transport)
    env = _env(item, resources, transport)
    headers = validate_placeholder_mapping(
        item.get("headers") or {}, field="MCP headers"
    )
    timeouts = (
        _timeout(item, "startup_timeout_seconds", DEFAULT_STARTUP_TIMEOUT_SECONDS),
        _timeout(item, "request_timeout_seconds", DEFAULT_REQUEST_TIMEOUT_SECONDS),
    )
    if transport == PluginTransport.STDIO.value:
        _check_stdio(command, url)
    else:
        url = _checked_http_url(
            url, command=command, args=args, oauth=auth_type == "oauth"
        )
    return McpServerValues(
        id=_component_id(item),
        name=name,
        slug=slug,
        transport=transport,
        command=command,
        args=list(args),
        cwd=cwd,
        env=env,
        resources=resources.model_dump(exclude_none=True),
        tool_policy=policy.model_dump(exclude_defaults=True),
        runtime_artifact=artifact.model_dump() if artifact else {},
        url=url,
        headers=headers,
        auth_type=auth_type,
        oauth_requirement_key=oauth_requirement_key,
        startup_timeout_seconds=timeouts[0],
        request_timeout_seconds=timeouts[1],
    )


def placeholder_keys(value: object) -> list[str]:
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


def _oauth_service(
    server: McpServerValues, link: RequirementLink | None, organization_id: uuid.UUID
) -> str:
    """Check an OAuth server against its requirement; return the requirement key."""
    if server["transport"] == "stdio":
        raise ValueError("OAuth is supported only on HTTP MCP transports")
    key = server["oauth_requirement_key"]
    service = link["service"] if link else None
    if (
        link is None
        or service is None
        or service.credential_type != "mcp_oauth"
        or not link.get("required", True)
    ):
        raise ValueError(
            f"OAuth server requirement '{key}' must reference a "
            "required MCP OAuth service"
        )
    endpoint = validate_oauth_server_url(server["url"])
    if service.oauth_server_url != endpoint:
        raise ValueError(
            "OAuth server URL must exactly match the credential service endpoint"
        )
    if service.organization_id not in {None, organization_id}:
        raise ValueError("Credential service is not visible to the plugin organization")
    return key


def validate_oauth_requirements(
    servers: Sequence[McpServerValues],
    requirements: Sequence[RequirementLink],
    *,
    organization_id: uuid.UUID,
) -> None:
    """Bind every OAuth server to a required MCP OAuth service with its URL."""
    by_key = {item["key"]: item for item in requirements}
    oauth_keys = {
        _oauth_service(
            server, by_key.get(server["oauth_requirement_key"]), organization_id
        )
        for server in servers
        if server["auth_type"] == "oauth"
    }
    for item in requirements:
        if (
            item["service"].credential_type == "mcp_oauth"
            and item["key"] not in oauth_keys
        ):
            raise ValueError("MCP OAuth services may only be used by OAuth MCP servers")


def validate_no_oauth_placeholders(
    servers: Sequence[McpServerValues], requirements: Sequence[RequirementLink]
) -> None:
    """Keep OAuth grants out of env and header placeholders."""
    oauth_keys = {
        item["key"]
        for item in requirements
        if item["service"].credential_type == "mcp_oauth"
    }
    for server in servers:
        for mapping in (server["env"], server["headers"]):
            for raw_value in mapping.values():
                if oauth_keys.intersection(PLACEHOLDER_RE.findall(raw_value)):
                    raise ValueError(
                        "MCP OAuth credentials cannot be used as plugin placeholders"
                    )
