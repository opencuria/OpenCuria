"""Names of the in-process MCP servers through which Claude Code reaches OpenCuria.

``opencuria`` carries the tools known when the run starts. Tools of plugins
enabled or edited mid-run go to ``opencuria_plugins``: adding or re-adding a
server never disturbs a call that is in flight on the other one.
"""

from __future__ import annotations

from collections.abc import Mapping

from mcp.server.lowlevel.server import request_ctx

SERVER_NAME = "opencuria"
PLUGIN_SERVER_NAME = "opencuria_plugins"
_PREFIXES = (f"mcp__{SERVER_NAME}__", f"mcp__{PLUGIN_SERVER_NAME}__")


def managed_wire_name(raw_name: str) -> str | None:
    """Return the wire tool name of an OpenCuria-served call, else ``None``."""
    for prefix in _PREFIXES:
        if raw_name.startswith(prefix):
            return raw_name[len(prefix) :]
    return None


def mcp_request_metadata() -> dict[str, object]:
    """Return the extra metadata of the MCP request being served ({} outside one)."""
    try:
        metadata = request_ctx.get().meta
    except LookupError:
        return {}
    return dict(metadata.model_extra or {}) if metadata is not None else {}


def claude_code_call_id(extra: Mapping[str, object]) -> str:
    """Return the tool call id Claude Code put into MCP request metadata."""
    nested = extra.get("claudecode") or extra.get("claudeCode") or {}
    fields: Mapping[str, object] = nested if isinstance(nested, dict) else {}
    return str(
        extra.get("claudecode/toolUseId")
        or fields.get("toolUseId")
        or fields.get("tool_use_id")
        or ""
    )
