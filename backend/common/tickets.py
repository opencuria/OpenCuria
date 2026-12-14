"""Single-use entry tickets and the cookies browsers exchange them for.

Browser surfaces outside the web app (the desktop viewer, web previews) load
as documents, so they cannot send the API's bearer token, and access tokens
never travel in URLs, where they would reach logs and documents. A client
exchanges its authenticated session for a ticket over REST; the surface
redeems it once for an HttpOnly cookie that authenticates every later
request. Tickets and cookies are signed, bound to one purpose, subject (a
workspace, a preview) and user, and expire. Redemption is recorded in the
Django cache, so single use holds across processes that share it. Every
purpose has its own signing salts: no ticket or cookie stands in for another.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import TypeGuard

from django.core import signing
from django.core.cache import cache


def _is_payload(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded signed value is a JSON object."""
    return isinstance(value, dict)


@dataclass(frozen=True)
class EntryTickets:
    """Tickets and cookies of one browser surface."""

    #: Names the salts and the nonce namespace; unique per purpose.
    purpose: str
    ticket_max_age: int = 60
    cookie_max_age: int = 3600

    def issue_ticket(self, subject: str, user_id: int) -> str:
        """Return a ticket that lets *user_id* enter *subject* once."""
        payload = {"w": subject, "u": int(user_id), "n": secrets.token_urlsafe(16)}
        return signing.dumps(payload, salt=f"opencuria.{self.purpose}-ticket")

    def redeem_ticket(self, ticket: str, subject: str) -> int | None:
        """Return the ticket's user ID once, or None if invalid, used or expired."""
        payload = self._load(ticket, "ticket", self.ticket_max_age, subject)
        if payload is None:
            return None
        user_id, nonce = payload.get("u"), payload.get("n")
        if type(user_id) is not int or not isinstance(nonce, str):
            return None
        if not cache.add(
            f"{self.purpose}-ticket:{nonce}",
            value=True,
            timeout=self.ticket_max_age + 5,
        ):
            return None
        return user_id

    def issue_cookie(self, subject: str, user_id: int) -> str:
        """Return the cookie value that binds *user_id* to *subject*."""
        return signing.dumps(
            {"w": subject, "u": int(user_id)}, salt=f"opencuria.{self.purpose}-cookie"
        )

    def read_cookie(self, value: str, subject: str) -> int | None:
        """Return the user ID of a valid cookie for *subject*, else None."""
        payload = self._load(value, "cookie", self.cookie_max_age, subject)
        user_id = None if payload is None else payload.get("u")
        return user_id if type(user_id) is int else None

    def _load(
        self, value: str, kind: str, max_age: int, subject: str
    ) -> dict[str, object] | None:
        """Return a signed payload of this purpose for *subject*, else None."""
        try:
            payload: object = signing.loads(
                value, salt=f"opencuria.{self.purpose}-{kind}", max_age=max_age
            )
        except signing.BadSignature:
            return None
        if not _is_payload(payload) or payload.get("w") != subject:
            return None
        return payload


#: The desktop viewer of a workspace (``/ws/desktop/<workspace_id>/``).
DESKTOP_TICKETS = EntryTickets("desktop", ticket_max_age=60, cookie_max_age=3600)
#: The web preview of a workspace process (its own origin, ``apps.previews``).
PREVIEW_TICKETS = EntryTickets("preview", ticket_max_age=60, cookie_max_age=12 * 3600)
