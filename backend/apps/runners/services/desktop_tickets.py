"""Signed credentials of the desktop viewer: entry tickets and the session cookie.

Access tokens never travel in viewer URLs, where they would reach logs and the
viewer document. A client exchanges its authenticated session for a ticket
over REST; the desktop proxy redeems it once for a path-scoped HttpOnly
cookie. Tickets are signed, bound to one user and workspace and expire after
``DESKTOP_TICKET_MAX_AGE_SECONDS``. Redemption is recorded in the Django
cache, so single use holds across processes that share it. Each credential
has its own signing salt, so neither can stand in for the other.
"""

from __future__ import annotations

import secrets
import uuid

from django.core import signing
from django.core.cache import cache

from apps.runners.domain.json_guards import is_object

DESKTOP_TICKET_MAX_AGE_SECONDS = 60
DESKTOP_COOKIE_MAX_AGE_SECONDS = 3600
_SALT = "opencuria.desktop-ticket"
_COOKIE_SALT = "opencuria.desktop-cookie"


def issue_desktop_ticket(workspace_id: uuid.UUID | str, user_id: int) -> str:
    """Return a ticket that lets *user_id* open the desktop of *workspace_id*."""
    payload = {
        "w": str(workspace_id),
        "u": int(user_id),
        "n": secrets.token_urlsafe(16),
    }
    return signing.dumps(payload, salt=_SALT)


def redeem_desktop_ticket(ticket: str, workspace_id: str) -> int | None:
    """Return the ticket's user ID once, or None if invalid, used or expired."""
    try:
        payload = signing.loads(
            ticket, salt=_SALT, max_age=DESKTOP_TICKET_MAX_AGE_SECONDS
        )
    except signing.BadSignature:
        return None
    if not is_object(payload) or payload.get("w") != str(workspace_id):
        return None
    user_id, nonce = payload.get("u"), payload.get("n")
    if not isinstance(user_id, int) or not isinstance(nonce, str):
        return None
    if not cache.add(
        f"desktop-ticket:{nonce}",
        value=True,
        timeout=DESKTOP_TICKET_MAX_AGE_SECONDS + 5,
    ):
        return None
    return user_id


def issue_desktop_cookie(workspace_id: uuid.UUID | str, user_id: int) -> str:
    """Return the ``desktop_auth`` value that binds *user_id* to one workspace."""
    return signing.dumps({"w": str(workspace_id), "u": int(user_id)}, salt=_COOKIE_SALT)


def read_desktop_cookie(value: str, workspace_id: str) -> int | None:
    """Return the user ID of a valid cookie for *workspace_id*, else None."""
    try:
        payload = signing.loads(
            value, salt=_COOKIE_SALT, max_age=DESKTOP_COOKIE_MAX_AGE_SECONDS
        )
    except signing.BadSignature:
        return None
    if not is_object(payload) or payload.get("w") != str(workspace_id):
        return None
    user_id = payload.get("u")
    return user_id if type(user_id) is int else None
