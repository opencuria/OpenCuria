"""Single-use entry tickets and the cookies browsers exchange them for.

Browser surfaces outside the web app (the desktop viewer, web previews) load
as documents, so they cannot send the API's bearer token, and access tokens
never travel in URLs, where they would reach logs and documents. A client
exchanges its authenticated session for a ticket over REST; the surface
redeems it once for an HttpOnly cookie that authenticates every later
request. Tickets and cookies are signed, bound to one purpose, subject (a
workspace, a preview), user and the session that issued them (opaque here,
named by ``apps.accounts``), and expire; their callers end them with that
session. Redemption is recorded in the Django cache, so single use holds
across processes that share it. Every purpose has its own signing salts: no
ticket or cookie stands in for another.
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
class EntryGrant:
    """Who a valid ticket or cookie admits, and the session it belongs to."""

    user_id: int
    session: str


def _grant(payload: dict[str, object]) -> EntryGrant | None:
    """Return the grant of a signed payload; None without a session."""
    user_id, session = payload.get("u"), payload.get("s")
    if type(user_id) is not int or not isinstance(session, str) or not session:
        return None
    return EntryGrant(user_id=user_id, session=session)


@dataclass(frozen=True)
class EntryTickets:
    """Tickets and cookies of one browser surface."""

    #: Names the salts and the nonce namespace; unique per purpose.
    purpose: str
    ticket_max_age: int = 60
    cookie_max_age: int = 3600

    def issue_ticket(self, subject: str, grant: EntryGrant) -> str:
        """Return a ticket that lets the grant's user enter *subject* once."""
        payload = {
            "w": subject,
            "u": int(grant.user_id),
            "s": grant.session,
            "n": secrets.token_urlsafe(16),
        }
        return signing.dumps(payload, salt=f"opencuria.{self.purpose}-ticket")

    def redeem_ticket(self, ticket: str, subject: str) -> EntryGrant | None:
        """Return the ticket's grant once, or None if invalid, used or expired."""
        payload = self._load(ticket, "ticket", self.ticket_max_age, subject)
        if payload is None:
            return None
        grant, nonce = _grant(payload), payload.get("n")
        if grant is None or not isinstance(nonce, str):
            return None
        if not cache.add(
            f"{self.purpose}-ticket:{nonce}",
            value=True,
            timeout=self.ticket_max_age + 5,
        ):
            return None
        return grant

    def issue_cookie(self, subject: str, grant: EntryGrant) -> str:
        """Return the cookie value that binds the grant to *subject*."""
        return signing.dumps(
            {"w": subject, "u": int(grant.user_id), "s": grant.session},
            salt=f"opencuria.{self.purpose}-cookie",
        )

    def read_cookie(self, value: str, subject: str) -> EntryGrant | None:
        """Return the grant of a valid cookie for *subject*, else None.

        The caller still checks that the grant's session has not ended.
        """
        payload = self._load(value, "cookie", self.cookie_max_age, subject)
        return None if payload is None else _grant(payload)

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
