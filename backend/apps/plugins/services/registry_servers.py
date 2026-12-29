"""MCP Registry ``server.json`` documents and how OpenCuria runs them.

Pure functions: :func:`parse_server` reads the parts of a registry entry
OpenCuria uses (schema 2025-09-29 and later), :func:`choose_transport`
picks how to run it and :func:`mcp_config` writes that choice as the
``mcpServers`` JSON the plugin editors already import.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse

from pydantic import JsonValue

from apps.plugins.models import JsonObject

#: ``{name}`` placeholders of registry inputs and URL templates.
_TEMPLATE_VARIABLE = re.compile(r"\{([A-Za-z0-9_.-]+)\}")
_SLUG_NOISE = re.compile(r"^(mcp-server-|server-|mcp-)|(-mcp-server|-mcp|-server)$")
#: Longest text taken from a registry entry, per field.
_MAX_TEXT = 2000

McpTransport = Literal["streamable_http", "sse", "stdio"]


class RegistryEntryError(ValueError):
    """A registry entry is malformed or cannot run in a workspace."""


@dataclass(frozen=True)
class RegistryIcon:
    """An icon a registry entry declares (HTTPS source, never loaded by clients)."""

    src: str
    mime_type: str = ""
    sizes: tuple[str, ...] = ()
    theme: str = ""


@dataclass(frozen=True)
class RegistryVariable:
    """A ``{name}`` placeholder inside an input value or URL."""

    secret: bool = False
    default: str = ""


@dataclass(frozen=True)
class RegistryInput:
    """An environment variable or HTTP header a server reads."""

    name: str
    description: str = ""
    value: str = ""
    default: str = ""
    required: bool = False
    secret: bool = False
    variables: dict[str, RegistryVariable] = field(
        default_factory=dict[str, RegistryVariable]
    )

    def needs_secret(self) -> bool:
        """Whether running the server needs a secret for this input."""
        return self.secret or any(
            variable.secret and f"{{{name}}}" in self.value
            for name, variable in self.variables.items()
        )

    def literal(self) -> str | None:
        """Return the value to send without the user, or None if they must give it."""
        if self.needs_secret():
            return None
        if self.value:
            filled = _fill(self.value, self.variables)
            # A placeholder without a default is the user's to fill in.
            return None if _TEMPLATE_VARIABLE.search(filled) else filled
        if self.default:
            return self.default
        return None if self.required else ""


@dataclass(frozen=True)
class RegistryRemote:
    """A hosted endpoint of a server."""

    transport: Literal["streamable_http", "sse"]
    url: str
    headers: tuple[RegistryInput, ...] = ()
    variables: dict[str, RegistryVariable] = field(
        default_factory=dict[str, RegistryVariable]
    )

    @property
    def resolved_url(self) -> str:
        """The URL with defaults for its variables (others stay ``{name}``)."""
        return _fill(self.url, self.variables)


@dataclass(frozen=True)
class RegistryPackage:
    """A package that runs the server locally over stdio."""

    registry_type: str
    identifier: str
    version: str
    arguments: tuple[str, ...] = ()
    env: tuple[RegistryInput, ...] = ()


@dataclass(frozen=True)
class RegistryServer:
    """The parts of a registry entry OpenCuria uses."""

    name: str
    version: str
    description: str = ""
    title: str = ""
    website_url: str = ""
    repository_url: str = ""
    icons: tuple[RegistryIcon, ...] = ()
    remotes: tuple[RegistryRemote, ...] = ()
    packages: tuple[RegistryPackage, ...] = ()

    @property
    def display_title(self) -> str:
        """The registry title, or a readable name derived from the entry name."""
        return self.title or title_from_name(self.name)

    @property
    def namespace_domain(self) -> str:
        """The domain of the reverse-DNS namespace (``com.notion`` → ``notion.com``)."""
        namespace = self.name.split("/", 1)[0]
        parts = [part for part in namespace.split(".") if part]
        if len(parts) < 2 or (parts[0] == "io" and parts[1] == "github"):
            return ""
        return ".".join(reversed(parts))


@dataclass(frozen=True)
class TransportChoice:
    """How OpenCuria runs a registry server: a remote URL or a stdio command."""

    transport: McpTransport
    url: str = ""
    command: str = ""
    args: tuple[str, ...] = ()
    #: Environment variables (stdio) or headers (remote).
    inputs: tuple[RegistryInput, ...] = ()
    #: The remote's URL template and its ``{name}`` variables.
    url_template: str = ""
    url_variables: dict[str, RegistryVariable] = field(
        default_factory=dict[str, RegistryVariable]
    )

    def secrets(self) -> tuple[RegistryInput, ...]:
        """Return the inputs the user has to give (secrets or required values)."""
        return tuple(item for item in self.inputs if item.literal() is None)

    def literal_inputs(self) -> dict[str, str]:
        """Return inputs whose values are known without the user, in order."""
        values: dict[str, str] = {}
        for item in self.inputs:
            literal = item.literal()
            if literal:
                values[item.name] = literal
        return values


def _fill(template: str, variables: dict[str, RegistryVariable]) -> str:
    """Replace ``{name}`` placeholders that have a non-secret default."""

    def replace(match: re.Match[str]) -> str:
        variable = variables.get(match.group(1))
        if variable is None or variable.secret or not variable.default:
            return match.group(0)
        return variable.default

    return _TEMPLATE_VARIABLE.sub(replace, template)


def title_from_name(name: str) -> str:
    """Return a readable title of a registry name (``acme/foo-mcp`` → Foo)."""
    namespace, _, server = name.partition("/")
    base = _SLUG_NOISE.sub("", server.lower())
    if not base or base == "mcp":
        parts = [part for part in namespace.split(".") if part]
        base = parts[-1] if parts else name
    words = re.sub(r"[-_.]+", " ", base).strip()
    return words[:1].upper() + words[1:] if words else name


def _text(value: JsonValue, limit: int = _MAX_TEXT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _https(value: JsonValue) -> str:
    text = _text(value, 2048)
    parsed = urlparse(text)
    return text if parsed.scheme == "https" and parsed.hostname else ""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _objects(value: JsonValue) -> list[JsonObject]:
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _sizes(raw: JsonValue) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(size for size in raw if isinstance(size, str))


def _variables(raw: JsonValue) -> dict[str, RegistryVariable]:
    return {
        str(name): RegistryVariable(
            secret=bool(spec.get("isSecret")),
            default=_text(spec.get("default")) or _text(spec.get("value")),
        )
        for name, spec in _object(raw).items()
        if isinstance(spec, dict)
    }


def _input(raw: JsonObject) -> RegistryInput | None:
    name = _text(raw.get("name"), 255)
    if not name:
        return None
    return RegistryInput(
        name=name,
        description=_text(raw.get("description")),
        value=_text(raw.get("value")),
        default=_text(raw.get("default")),
        required=bool(raw.get("isRequired")),
        secret=bool(raw.get("isSecret")),
        variables=_variables(raw.get("variables")),
    )


def _inputs(raw: JsonValue) -> tuple[RegistryInput, ...]:
    return tuple(item for item in map(_input, _objects(raw)) if item is not None)


def _remote(raw: JsonObject) -> RegistryRemote | None:
    kind = raw.get("type")
    url = _https(raw.get("url"))
    if kind not in {"streamable-http", "sse"} or not url:
        return None
    return RegistryRemote(
        transport="sse" if kind == "sse" else "streamable_http",
        url=url,
        headers=_inputs(raw.get("headers")),
        variables=_variables(raw.get("variables")),
    )


def _argument(raw: JsonObject) -> tuple[str, ...]:
    """Return a package argument with a fixed value (others are skipped)."""
    value = _text(raw.get("value")) or _text(raw.get("default"))
    if _TEMPLATE_VARIABLE.search(value):
        value = _fill(value, _variables(raw.get("variables")))
        if _TEMPLATE_VARIABLE.search(value):
            return ()
    if raw.get("type") == "named":
        name = _text(raw.get("name"), 255)
        if not name:
            return ()
        return (name, value) if value else ()
    return (value,) if value else ()


def _package(raw: JsonObject, server_version: str) -> RegistryPackage | None:
    transport = _object(raw.get("transport")).get("type")
    identifier = _text(raw.get("identifier"), 255)
    if transport != "stdio" or not identifier:
        return None
    return RegistryPackage(
        registry_type=_text(raw.get("registryType"), 32),
        identifier=identifier,
        version=_text(raw.get("version"), 64) or server_version,
        arguments=tuple(
            part
            for argument in _objects(raw.get("packageArguments"))
            for part in _argument(argument)
        ),
        env=_inputs(raw.get("environmentVariables")),
    )


def parse_server(raw: JsonValue) -> RegistryServer:
    """Read a registry ``server`` object (or a ``{"server": ...}`` response).

    Raises:
        RegistryEntryError: Without a name or version.
    """
    document = _object(raw)
    server = _object(document.get("server")) if "server" in document else document
    name = _text(server.get("name"), 255)
    version = _text(server.get("version"), 64)
    if not name or not version:
        raise RegistryEntryError("The registry entry has no name or version")
    return RegistryServer(
        name=name,
        version=version,
        title=_text(server.get("title"), 255),
        description=_text(server.get("description")),
        website_url=_https(server.get("websiteUrl")),
        repository_url=_https(_object(server.get("repository")).get("url")),
        icons=tuple(
            RegistryIcon(
                src=_https(icon.get("src")),
                mime_type=_text(icon.get("mimeType"), 64).lower(),
                sizes=_sizes(icon.get("sizes")),
                theme=_text(icon.get("theme"), 16).lower(),
            )
            for icon in _objects(server.get("icons"))
            if _https(icon.get("src"))
        ),
        remotes=tuple(
            remote
            for remote in map(_remote, _objects(server.get("remotes")))
            if remote is not None
        ),
        packages=tuple(
            package
            for package in (
                _package(item, version) for item in _objects(server.get("packages"))
            )
            if package is not None
        ),
    )


def _package_command(package: RegistryPackage) -> tuple[str, tuple[str, ...]] | None:
    """Return the pinned command line of an npm or PyPI package (else None)."""
    if package.registry_type == "npm":
        return "npx", ("-y", f"{package.identifier}@{package.version}")
    if package.registry_type == "pypi":
        return "uvx", (f"{package.identifier}=={package.version}",)
    # OCI images need Docker and other registries a runtime workspaces lack.
    return None


def _remote_choice(remote: RegistryRemote) -> TransportChoice:
    return TransportChoice(
        remote.transport,
        remote.resolved_url,
        inputs=remote.headers,
        url_template=remote.url,
        url_variables=dict(remote.variables),
    )


def choose_transport(
    server: RegistryServer, *, remote_url: str = ""
) -> TransportChoice:
    """Pick how to run *server*: the named remote, else streamable HTTP, SSE, stdio.

    Raises:
        RegistryEntryError: If *remote_url* is not one of its remotes or no
            remote or npm/PyPI package can run in a workspace.
    """
    if remote_url:
        remote = next((r for r in server.remotes if r.url == remote_url), None)
        if remote is None:
            raise RegistryEntryError(f"{server.name} has no remote {remote_url}")
        return _remote_choice(remote)
    for kind in ("streamable_http", "sse"):
        remote = next((r for r in server.remotes if r.transport == kind), None)
        if remote is not None:
            return _remote_choice(remote)
    for package in server.packages:
        command = _package_command(package)
        if command is not None:
            program, prefix = command
            return TransportChoice(
                "stdio",
                command=program,
                args=(*prefix, *package.arguments),
                inputs=package.env,
            )
    raise RegistryEntryError(
        f"{server.name} has no remote and no npm or PyPI package to run"
    )


@dataclass(frozen=True)
class ImportSetting:
    """A non-secret value the user gives, as a plugin setting."""

    key: str
    label: str
    description: str = ""
    required: bool = False
    default: str = ""


def _setting_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    if not key or not key[0].isalpha():
        key = f"value_{key}".strip("_")
    return key[:64]


def import_settings(
    choice: TransportChoice,
) -> tuple[str, dict[str, str], list[ImportSetting]]:
    """Turn what the user gives without a secret into settings.

    Returns the URL with ``{{setting.KEY}}`` for its non-secret variables,
    the inputs that become settings (name to placeholder) and the settings.
    """
    settings: list[ImportSetting] = []
    url = choice.url
    if choice.url_template:

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            variable = choice.url_variables.get(name)
            if variable is None or variable.secret:
                return match.group(0)
            key = _setting_key(name)
            if all(item.key != key for item in settings):
                settings.append(
                    ImportSetting(
                        key=key,
                        label=name,
                        required=not variable.default,
                        default=variable.default,
                    )
                )
            return "{{setting." + key + "}}"

        url = _TEMPLATE_VARIABLE.sub(replace, choice.url_template)
    placeholders: dict[str, str] = {}
    for item in choice.inputs:
        if item.needs_secret() or item.literal() is not None:
            continue
        key = _setting_key(item.name)
        placeholders[item.name] = "{{setting." + key + "}}"
        settings.append(
            ImportSetting(
                key=key,
                label=item.name,
                description=item.description,
                required=item.required,
                default=item.default,
            )
        )
    return url, placeholders, settings


def mcp_config(choice: TransportChoice, key: str) -> JsonObject:
    """Write *choice* as an ``mcpServers`` JSON.

    Secrets the user gives are ``${NAME}``; other values the user gives are
    settings (``{{setting.KEY}}``, see :func:`import_settings`).
    """
    url, placeholders, _ = import_settings(choice)
    values: dict[str, JsonValue] = {
        item.name: item.literal() or placeholders.get(item.name) or f"${{{item.name}}}"
        for item in choice.inputs
        if item.literal() != ""
    }
    if choice.transport == "stdio":
        config: JsonObject = {"command": choice.command, "args": list(choice.args)}
        if values:
            config["env"] = values
    else:
        config = {"type": "sse" if choice.transport == "sse" else "http", "url": url}
        if values:
            config["headers"] = values
    return {"mcpServers": {key: config}}
