"""Registration point for the MCP server built into OpenCuria (``builtin``).

The harness never imports the apps built on it. The app serving the
built-in server (``apps.mcp_app``) registers its opener from
``AppConfig.ready()``; connections with the ``builtin`` transport open it
for their run's workspace, organization, chat and mode.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

#: ``(tool name, arguments) -> why the call needs the user's approval``.
ApprovalCheck = Callable[[str, dict[str, Any]], Awaitable[str | None]]


@dataclass(frozen=True)
class BuiltinServer:
    """One run's in-process server: client streams and its approval policy."""

    #: ``(read, write)`` client streams.
    streams: Any
    #: Returns a reason when a call must be approved by the user, else None.
    approval_reason: ApprovalCheck


#: ``(workspace_id, organization_id, *, session_id, mode)`` -> async context.
BuiltinServerOpener = Callable[..., AbstractAsyncContextManager[BuiltinServer]]

_opener: BuiltinServerOpener | None = None


def register_builtin_server(opener: BuiltinServerOpener) -> None:
    """Install the process-wide opener of the built-in MCP server."""
    global _opener
    _opener = opener


def open_builtin_server(
    workspace_id: Any, organization_id: Any, *, session_id: str, mode: str
) -> AbstractAsyncContextManager[BuiltinServer]:
    """Return the built-in server for one run.

    *session_id* is the calling chat and *mode* its mode (``build`` or
    ``plan``); the server never acts on that chat's tree or grants a looser
    mode.

    Raises:
        RuntimeError: If no app has registered the built-in server.
    """
    if _opener is None:
        raise RuntimeError("No built-in MCP server registered")
    return _opener(workspace_id, organization_id, session_id=session_id, mode=mode)
