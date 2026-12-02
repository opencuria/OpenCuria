"""Resolve plugin MCP servers for one run into unopened connections."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.runtime_snapshot import (
    McpServerUnavailableError,
    PreparedPluginRuntime,
)

from .connection import McpServerConnection
from .discovery import McpServerHealthError

log = structlog.get_logger(__name__)


def record_skip(
    skipped: list[dict[str, str]], *, plugin: str, server: str, error: Exception
) -> None:
    """Record a server skip with a bounded, secret-free error note.

    The note keeps the exception *type* plus a short sanitized hint so
    operators can tell a runner timeout from a bad binary path without
    leaking payloads (stdout/stderr may carry secrets). The chained
    traceback stays attached via ``exc_info`` for debugging.
    """
    detail = str(error).strip().splitlines()[0][:200] if str(error).strip() else ""
    note = f"{type(error).__name__}: skipped" + (f" ({detail})" if detail else "")
    skipped.append({"plugin": plugin, "server": server, "error": note})
    log.warning(
        "mcp_server_skipped",
        plugin=plugin,
        server=server,
        error=note,
        exc_info=error,
    )


def is_computer_use(plugin: Any, server: Any) -> bool:
    """Whether *server* is the Computer Use REPL (managed desktop kind)."""
    return server.tool_policy.get("desktop_kind") == "computeruse" or (
        plugin.slug == "computer-use" and server.slug == "cua_repl"
    )


@dataclass
class ServerEntry:
    """A guest-resolved server with its rendered configuration for one run."""

    plugin: Any
    server: Any
    env: dict[str, str] = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    oauth_credential_id: Any = field(default=None, repr=False)


def resolve_server_entries(
    prepared: PreparedPluginRuntime, guest_name: str, skipped: list[dict[str, str]]
) -> list[ServerEntry]:
    """Resolve guest overrides and credentials; record unusable servers."""
    entries: list[ServerEntry] = []
    for plugin in prepared.snapshot.plugins:
        plaintexts = prepared.plaintexts_for(plugin.id)
        for configured in plugin.mcp_servers:
            try:
                server = configured.for_guest(guest_name)
            except McpServerUnavailableError as exc:
                record_skip(
                    skipped,
                    plugin=plugin.slug,
                    server=configured.slug,
                    error=exc,
                )
                continue
            try:
                rendered_env, rendered_headers = plugin_runtime.render_server_config(
                    plugin, server, plaintexts
                )
            except plugin_runtime.PluginCredentialConfigError:
                raise
            except Exception as exc:
                record_skip(skipped, plugin=plugin.slug, server=server.slug, error=exc)
                continue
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
    workspace_id: Any,
    organization_id: Any,
    run_context: dict[str, Any],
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
    connection: McpServerConnection, server: Any, accessor: Any
) -> None:
    """Provision the server's runtime artifact (if any) and open *connection*."""
    if server.runtime_artifact:
        artifact = await accessor.ensure_runtime_artifact(
            server.runtime_artifact["id"],
            server.runtime_artifact["version"],
        )
        connection.command = [artifact["path"], *list(server.args)]
    await connection.open(accessor)
