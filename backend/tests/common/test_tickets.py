"""Single-use entry tickets and purpose-bound cookies of browser surfaces."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid

import pytest
from django.conf import settings
from django.core import signing
from django.core.cache import cache

from common.tickets import DESKTOP_TICKETS, PREVIEW_TICKETS, EntryTickets


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def test_ticket_redeems_once_for_its_subject():
    workspace_id = str(uuid.uuid4())
    ticket = DESKTOP_TICKETS.issue_ticket(workspace_id, 7)

    assert len(ticket) < 200
    assert "." not in ticket.split(":")[0]  # not a JWT
    assert DESKTOP_TICKETS.redeem_ticket(ticket, str(uuid.uuid4())) is None
    assert DESKTOP_TICKETS.redeem_ticket(ticket, workspace_id) == 7
    assert DESKTOP_TICKETS.redeem_ticket(ticket, workspace_id) is None


def test_ticket_rejects_tampering_expiry_and_foreign_signatures():
    workspace_id = str(uuid.uuid4())
    ticket = DESKTOP_TICKETS.issue_ticket(workspace_id, 7)
    forged = signing.dumps({"w": workspace_id, "u": 1, "n": "x"}, salt="other")
    no_user = signing.dumps(
        {"w": workspace_id, "u": "7", "n": "x"}, salt="opencuria.desktop-ticket"
    )

    assert DESKTOP_TICKETS.redeem_ticket(ticket[:-2] + "xx", workspace_id) is None
    assert DESKTOP_TICKETS.redeem_ticket(forged, workspace_id) is None
    assert DESKTOP_TICKETS.redeem_ticket(no_user, workspace_id) is None
    assert DESKTOP_TICKETS.redeem_ticket("", workspace_id) is None

    expired = EntryTickets("desktop", ticket_max_age=-1)
    assert expired.redeem_ticket(ticket, workspace_id) is None


def test_purposes_never_accept_each_others_credentials():
    """A desktop ticket opens no preview, and no ticket works as a cookie."""
    subject = "k3x7"
    desktop = DESKTOP_TICKETS.issue_ticket(subject, 3)
    preview_cookie = PREVIEW_TICKETS.issue_cookie(subject, 3)

    assert PREVIEW_TICKETS.redeem_ticket(desktop, subject) is None
    assert DESKTOP_TICKETS.read_cookie(preview_cookie, subject) is None
    assert PREVIEW_TICKETS.read_cookie(preview_cookie, subject) == 3
    assert PREVIEW_TICKETS.cookie_max_age > DESKTOP_TICKETS.cookie_max_age


def test_cookies_are_bound_to_their_purpose_subject_and_user():
    """Only a cookie signed for this purpose and subject yields an int user."""
    workspace_id = str(uuid.uuid4())
    cookie = DESKTOP_TICKETS.issue_cookie(workspace_id, 5)
    assert DESKTOP_TICKETS.read_cookie(cookie, workspace_id) == 5
    assert DESKTOP_TICKETS.read_cookie(cookie, str(uuid.uuid4())) is None
    ticket = DESKTOP_TICKETS.issue_ticket(workspace_id, 5)
    assert DESKTOP_TICKETS.read_cookie(ticket, workspace_id) is None
    payload = f"{workspace_id}:{'0' * 100}5:{int(time.time())}"
    raw_mac = hmac.new(
        settings.SECRET_KEY.encode(), payload.encode(), hashlib.sha256
    ).hexdigest()[:32]
    assert DESKTOP_TICKETS.read_cookie(f"{payload}:{raw_mac}", workspace_id) is None
    assert DESKTOP_TICKETS.read_cookie(cookie + "x", workspace_id) is None
