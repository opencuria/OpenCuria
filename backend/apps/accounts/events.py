"""Sign-in events published to the apps built on accounts.

Accounts is the foundational context and never imports its consumers: they
connect a receiver from their ``AppConfig.ready()``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import structlog
from django.dispatch import Signal

from .models import LoginSession, User

log = structlog.get_logger(__name__)

login_sessions_ended = Signal()
"""Sent with ``session_ids`` once the end of a user's login sessions is committed.

A failing receiver never fails the sign-out or password change behind it.

A session also ends without this event: when it expires, when its account is
disabled and when the password changes outside the app (``LoginSession.is_live``).
"""


password_reset = Signal()
"""Sent with ``user`` when a reset link sets a password, in the same transaction.

Whoever recovers an account must be alone in it: receivers end every other
access that signs in as the user. A failing receiver fails the reset.
"""


def on_password_reset(receiver: Callable[..., None]) -> None:
    """Subscribe *receiver* to :data:`password_reset`."""
    password_reset.connect(receiver)


def publish_password_reset(user: User) -> None:
    """Let subscribed apps end the access they gave out for *user*."""
    password_reset.send(sender=User, user=user)


def publish_login_sessions_ended(session_ids: list[uuid.UUID]) -> None:
    """Let subscribed apps drop what these sessions left with them."""
    results = login_sessions_ended.send_robust(
        sender=LoginSession, session_ids=session_ids
    )
    for receiver, result in results:
        if isinstance(result, Exception):
            log.error(
                "login_sessions_ended_receiver_failed",
                receiver=getattr(receiver, "__qualname__", repr(receiver)),
                exc_info=result,
                secret_safe=True,
            )
