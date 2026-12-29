"""Session access rules shared by adapters and run orchestration.

Workspace membership and visibility belong to the runners context. Once a
caller can see a workspace, these rules decide whether it may address a child
conversation or use a session's personal external-engine authorization.
Only identity values cross this boundary; no persistence or live run is needed.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

from common.exceptions import AuthenticationError

if TYPE_CHECKING:
    from apps.harness.models.sessions import HarnessSession


class SessionAccessService:
    """Authorize session operations independently of transport and execution."""

    @staticmethod
    def require_external_owner(
        *,
        engine_id: str,
        owner_id: object | None,
        user_id: object | None,
        message: str = (
            "Only the session owner may use its external engine connection"
        ),
    ) -> None:
        """Require a known, matching owner when using a personal engine account."""
        if engine_id == "native":
            return
        if user_id is None or owner_id is None or str(user_id) != str(owner_id):
            raise AuthenticationError(message)

    @staticmethod
    def require_removal(
        session: HarnessSession,
        *,
        user_id: object,
        manages_workspace: Callable[[], bool],
    ) -> None:
        """Let a chat's starter delete it, and members who manage its workspace.

        Members a workspace is shared with for use delete their own chats
        only; *manages_workspace* asks the runners context about the rest.
        """
        if session.created_by_id is not None and str(session.created_by_id) == str(
            user_id
        ):
            return
        if not manages_workspace():
            raise AuthenticationError(
                "Only whoever started this chat, or a member who manages its "
                "workspace, can delete it"
            )

    @staticmethod
    def require_user_promptable(parent_id: uuid.UUID | None) -> None:
        """Reject user prompts and forks of internally managed subagent chats.

        Internal child execution deliberately does not call this rule.
        """
        if parent_id is not None:
            raise ValueError("Cannot send messages to a subagent session")
