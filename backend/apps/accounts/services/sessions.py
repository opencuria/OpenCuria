"""Login sessions: list and end them, and check the browser surfaces' grants.

A login opens a session (``AuthBackend.generate_tokens``). Desktop viewer
and web preview tickets name the session that issued them, as an opaque
string of ``common.tickets``: ``s:<session id>`` for a login session and
``k:<key id>`` for an API key, which is managed on its own. Ending a session
ends its tokens, its tickets and cookies, and closes its open connections
(``common.session_watch``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from apps.accounts.events import publish_login_sessions_ended
from apps.accounts.models import User
from apps.accounts.repositories import APIKeyRepository, LoginSessionRepository
from apps.accounts.services.devices import describe_device
from common.exceptions import NotFoundError
from common.session_watch import announce_ended_session

_SESSION_PREFIX = "s:"
_API_KEY_PREFIX = "k:"


def session_ref(session_id: uuid.UUID) -> str:
    """Return the grant string of a login session."""
    return f"{_SESSION_PREFIX}{session_id}"


def api_key_ref(key_id: uuid.UUID) -> str:
    """Return the grant string of an API key."""
    return f"{_API_KEY_PREFIX}{key_id}"


def _parse(ref: str, prefix: str) -> uuid.UUID | None:
    if not ref.startswith(prefix):
        return None
    try:
        return uuid.UUID(ref.removeprefix(prefix))
    except ValueError:
        return None


@dataclass(frozen=True)
class SessionView:
    """A session as its user sees it in the list of signed-in devices."""

    id: uuid.UUID
    device: str
    created_at: datetime
    last_used_at: datetime
    current: bool


class LoginSessionService:
    """The signed-in devices of a user and the grants of browser surfaces."""

    def __init__(self) -> None:
        self.sessions = LoginSessionRepository

    def list(self, user: User, current: uuid.UUID | None) -> list[SessionView]:
        """Return the live sessions of *user*, the one in use marked *current*."""
        now = timezone.now()
        return [
            SessionView(
                id=session.id,
                device=describe_device(session.user_agent),
                created_at=session.created_at,
                last_used_at=session.last_used_at,
                current=session.id == current,
            )
            for session in self.sessions.list_open(user, now)
            if session.is_live(now)
        ]

    def end(self, user: User, session_id: uuid.UUID) -> None:
        """End one open session of *user*.

        Raises:
            NotFoundError: The session is not an open session of *user*.
        """
        with transaction.atomic():
            ended = self.sessions.revoke(user, timezone.now(), session_id)
        if not ended:
            raise NotFoundError("Session")
        _close(user, ended)

    def end_all(self, user: User) -> None:
        """End every session of *user*, on every device."""
        with transaction.atomic():
            ended = self.sessions.revoke(user, timezone.now())
        _close(user, ended)

    @staticmethod
    def grant_live(ref: str, user_id: int) -> bool:
        """Whether a ticket's or cookie's session still admits *user_id*."""
        session_id = _parse(ref, _SESSION_PREFIX)
        if session_id is not None:
            session = LoginSessionRepository.get_with_user(session_id)
            return (
                session is not None
                and session.user_id == user_id
                and session.is_live(timezone.now())
            )
        key_id = _parse(ref, _API_KEY_PREFIX)
        return key_id is not None and APIKeyRepository.is_active_for_user(
            key_id, user_id
        )


async def grant_lasts(ref: str, user_id: int) -> bool:
    """Whether a grant still admits *user_id*; for connections that stay open."""
    return await sync_to_async(LoginSessionService.grant_live)(ref, user_id)


def close_connections(user_id: int) -> None:
    """Close what ended sessions and keys of a user still have open, once committed."""
    transaction.on_commit(partial(announce_ended_session, user_id))


def _close(user: User, ended: list[uuid.UUID]) -> None:
    if not ended:
        return
    close_connections(user.id)
    transaction.on_commit(partial(publish_login_sessions_ended, ended))
