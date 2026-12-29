"""Registration point for the MCP server built into OpenCuria (``builtin``).

The harness never imports the apps built on it. The app serving the
built-in server (``apps.mcp_app``) registers its opener from
``AppConfig.ready()``; connections with the ``builtin`` transport open it
for their run's workspace, organization, chat, mode and user.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from apps.harness.permissions.approvals import Approval

from .streams import SessionStreams

#: ``(tool name, arguments) -> what the user must approve``, or None.
ApprovalCheck = Callable[[str, dict[str, Any]], Awaitable[Approval | None]]


@dataclass(frozen=True)
class BuiltinServer:
    """One run's in-process server: client streams and its approval policy."""

    #: ``(read, write)`` client streams.
    streams: SessionStreams
    #: Tells which calls the user must approve.
    approval: ApprovalCheck


class BuiltinServerOpener(Protocol):
    """Opens the built-in server for one run (``apps.mcp_app.inprocess.connect``)."""

    def __call__(
        self,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        session_id: str = "",
        mode: str = "",
        user_id: str = "",
    ) -> AbstractAsyncContextManager[BuiltinServer]:
        """Return the server's async context for the run."""
        ...


class _Registration:
    """The process-wide opener, installed once at app start."""

    def __init__(self) -> None:
        self.opener: BuiltinServerOpener | None = None


_registration = _Registration()


def register_builtin_server(opener: BuiltinServerOpener) -> None:
    """Install the process-wide opener of the built-in MCP server."""
    _registration.opener = opener


def open_builtin_server(
    workspace_id: uuid.UUID,
    organization_id: uuid.UUID,
    *,
    session_id: str,
    mode: str,
    user_id: str = "",
) -> AbstractAsyncContextManager[BuiltinServer]:
    """Return the built-in server for one run.

    *session_id* is the calling chat and *mode* its mode (``build`` or
    ``plan``); the server never acts on that chat's tree or grants a looser
    mode. It acts for *user_id*, the member who started the run (empty: the
    workspace owner).

    Raises:
        RuntimeError: If no app has registered the built-in server.
    """
    opener = _registration.opener
    if opener is None:
        raise RuntimeError("No built-in MCP server registered")
    return opener(
        workspace_id,
        organization_id,
        session_id=session_id,
        mode=mode,
        user_id=user_id,
    )
