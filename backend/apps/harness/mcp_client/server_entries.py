"""Resolve plugin MCP servers for one run into unopened connections."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import structlog

from apps.harness.access.base import ACCESSOR_FAILURES, WorkspaceAccessor
from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.runtime_snapshot import (
    EffectivePluginSnapshot,
    McpServerUnavailableError,
    PluginMcpServerSnapshot,
    PreparedPluginRuntime,
)

from .connection import McpServerConnection
from .discovery import McpServerHealthError

log = structlog.get_logger(__name__)

#: What opening one server raises when the server, its runtime artifact,
#: its desktop or the workspace fails (health errors are RuntimeErrors).
#: The server is skipped and the run goes on.
SERVER_FAILURES: tuple[type[Exception], ...] = ACCESSOR_FAILURES


def record_skip(
    skipped: list[dict[str, str]], *, plugin: str, server: str, error: Exception
) -> None:
    """Record a server skip with a bounded error note for the model.

    The note keeps the exception *type* plus the first line of its message so
    the agent can tell a runner timeout from a bad binary path; later lines
    (stdout/stderr tails) are dropped. Logs never carry the note (see
    :func:`skips_for_log`): they get the type and the chained traceback
    without messages.
    """
    detail = str(error).strip().splitlines()[0][:200] if str(error).strip() else ""
    error_type = type(error).__name__
    note = f"{error_type}: skipped" + (f" ({detail})" if detail else "")
    skipped.append(
        {"plugin": plugin, "server": server, "error": note, "error_type": error_type}
    )
    log.warning(
        "mcp_server_skipped",
        plugin=plugin,
        server=server,
        error_type=error_type,
        exc_info=error,
        secret_safe=True,
    )


def skips_for_log(skipped: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return skip records without their notes, whose message line may quote secrets."""
    return [
        {key: value for key, value in item.items() if key != "error"}
        for item in skipped
    ]


def is_computer_use(
    plugin: EffectivePluginSnapshot, server: PluginMcpServerSnapshot
) -> bool:
    """Whether *server* is the Computer Use REPL (managed desktop kind)."""
    return server.tool_policy.get("desktop_kind") == "computeruse" or (
        plugin.slug == "computer-use" and server.slug == "cua_repl"
    )


@dataclass
class ServerEntry:
    """A guest-resolved server with its rendered configuration for one run."""

    plugin: EffectivePluginSnapshot
    server: PluginMcpServerSnapshot
    env: dict[str, str] = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    oauth_credential_id: uuid.UUID | None = field(default=None, repr=False)


def resolve_server_entries(
    prepared: PreparedPluginRuntime, guest_name: str, skipped: list[dict[str, str]]
) -> list[ServerEntry]:
    """Resolve guest overrides and credentials; record unusable servers.

    Raises:
        PluginCredentialConfigError: A server's credentials are misconfigured.
    """
    entries: list[ServerEntry] = []
    for plugin in prepared.snapshot.plugins:
        plaintexts = prepared.plaintexts_for(plugin.id)
        for configured in plugin.mcp_servers:
            try:
                server = configured.for_guest(guest_name)
            except McpServerUnavailableError as exc:
                record_skip(
                    skipped, plugin=plugin.slug, server=configured.slug, error=exc
                )
                continue
            rendered_env, rendered_headers = plugin_runtime.render_server_config(
                plugin, server, plaintexts
            )
            oauth_credential_id = prepared.oauth_credentials.get(server.id)
            if server.auth_type == "oauth" and not oauth_credential_id:
                record_skip(
                    skipped,
                    plugin=plugin.slug,
                    server=server.slug,
                    error=McpServerHealthError("MCP OAuth credential is disconnected"),
                )
                continue
            entries.append(
                ServerEntry(
                    plugin=plugin,
                    server=server,
                    env=rendered_env,
                    headers=rendered_headers,
                    oauth_credential_id=oauth_credential_id,
                )
            )
    return entries


def new_connection(
    entry: ServerEntry,
    *,
    workspace_id: uuid.UUID,
    organization_id: uuid.UUID,
    run_context: dict[str, object],
) -> McpServerConnection:
    """Build an unopened connection for *entry*."""
    plugin, server = entry.plugin, entry.server
    return McpServerConnection(
        plugin_id=plugin.id,
        plugin_slug=plugin.slug,
        plugin_name=plugin.name,
        server_id=server.id,
        server_slug=server.slug,
        server_name=server.name,
        transport=server.transport,
        tool_policy=dict(server.tool_policy),
        run_context=dict(run_context),
        command=(
            [server.command, *list(server.args)]
            if (server.transport or "").lower() == "stdio"
            else []
        ),
        cwd=server.cwd or "/workspace",
        env=dict(entry.env),
        url=server.url or "",
        headers=dict(entry.headers),
        oauth_credential_id=entry.oauth_credential_id,
        oauth_service_id=server.oauth_service_id,
        workspace_id=workspace_id,
        organization_id=organization_id,
        startup_timeout_seconds=float(server.startup_timeout_seconds or 30),
        request_timeout_seconds=float(server.request_timeout_seconds or 60),
    )


async def open_server_connection(
    connection: McpServerConnection,
    server: PluginMcpServerSnapshot,
    accessor: WorkspaceAccessor,
) -> None:
    """Provision the server's runtime artifact (if any) and open *connection*."""
    artifact = server.runtime_artifact
    if artifact:
        provisioned = await accessor.ensure_runtime_artifact(
            str(artifact["id"]), str(artifact["version"])
        )
        path = provisioned.get("path")
        if not isinstance(path, str) or not path:
            raise McpServerHealthError(
                f"MCP server {server.slug} runtime artifact has no path"
            )
        connection.command = [path, *list(server.args)]
    await connection.open(accessor)
