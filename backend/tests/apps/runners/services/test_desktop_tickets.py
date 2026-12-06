"""Single-use desktop viewer tickets and purpose-bound desktop cookies."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid

import pytest
from django.conf import settings
from django.core import signing
from django.core.cache import cache

from apps.runners.services import desktop_tickets
from apps.runners.services.desktop_tickets import (
    issue_desktop_cookie,
    issue_desktop_ticket,
    read_desktop_cookie,
    redeem_desktop_ticket,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def test_ticket_redeems_once_for_its_workspace():
    workspace_id = str(uuid.uuid4())
    ticket = issue_desktop_ticket(workspace_id, 7)

    assert len(ticket) < 200
    assert "." not in ticket.split(":")[0]  # not a JWT
    assert redeem_desktop_ticket(ticket, str(uuid.uuid4())) is None
    assert redeem_desktop_ticket(ticket, workspace_id) == 7
    assert redeem_desktop_ticket(ticket, workspace_id) is None


def test_ticket_rejects_tampering_expiry_and_foreign_signatures(monkeypatch):
    workspace_id = str(uuid.uuid4())
    ticket = issue_desktop_ticket(workspace_id, 7)
    forged = signing.dumps({"w": workspace_id, "u": 1, "n": "x"}, salt="other")

    assert redeem_desktop_ticket(ticket[:-2] + "xx", workspace_id) is None
    assert redeem_desktop_ticket(forged, workspace_id) is None
    assert redeem_desktop_ticket("", workspace_id) is None

    monkeypatch.setattr(desktop_tickets, "DESKTOP_TICKET_MAX_AGE_SECONDS", -1)
    assert redeem_desktop_ticket(ticket, workspace_id) is None


def test_desktop_cookies_are_bound_to_their_purpose_workspace_and_user():
    """Only a cookie signed for this purpose and workspace yields an int user."""
    workspace_id = str(uuid.uuid4())
    cookie = issue_desktop_cookie(workspace_id, 5)
    assert read_desktop_cookie(cookie, workspace_id) == 5
    assert read_desktop_cookie(cookie, str(uuid.uuid4())) is None
    ticket = issue_desktop_ticket(workspace_id, 5)
    assert read_desktop_cookie(ticket, workspace_id) is None
    payload = f"{workspace_id}:{'0' * 100}5:{int(time.time())}"
    raw_mac = hmac.new(
        settings.SECRET_KEY.encode(), payload.encode(), hashlib.sha256
    ).hexdigest()[:32]
    assert read_desktop_cookie(f"{payload}:{raw_mac}", workspace_id) is None
    assert read_desktop_cookie(cookie + "x", workspace_id) is None
