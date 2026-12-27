"""Tests for the client of the REST API."""

import pytest

from live_update.api import RefusedError
from live_update.tools import CheckError

LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"


def tokens(access):
    return 200, {"access_token": access, "refresh_token": f"{access}-refresh"}


def test_requests_carry_the_login_and_the_organization(api, web):
    web.answers["POST", LOGIN] = [tokens("fresh")]
    api.account.access = ""
    api.sign_in()
    api.account.organization = "org"

    api.get("/runners/")

    login, asked = web.asked
    assert login.body == {"email": "a@example.com", "password": "secret"}
    assert "authorization" not in login.headers
    assert asked.headers["authorization"] == "Bearer fresh"
    assert asked.headers["x-organization-id"] == "org"


def test_a_token_that_is_over_is_renewed_once(api, web):
    api.account.refresh = "old-refresh"
    web.answers["GET", "/api/v1/runners/"] = [(401, {}), (200, [{"id": "r"}])]
    web.answers["POST", REFRESH] = [tokens("fresh")]

    assert api.rows("/runners/") == [{"id": "r"}]

    assert web.asked[1].body == {"refresh_token": "old-refresh"}
    assert web.asked[2].headers["authorization"] == "Bearer fresh"
    assert api.account.refresh == "fresh-refresh"


def test_no_answer_is_tried_again_and_every_attempt_is_remembered(api, web, clock):
    path = "/api/v1/harness/sessions/s/abort"
    web.answers["POST", path] = [(0, None), (502, {}), (200, {"status": "idle"})]

    assert api.post("/harness/sessions/s/abort") == {"status": "idle"}

    assert [one.status for one in api.tries] == [0, 502, 200]
    assert "RemoteDisconnected" in api.tries[0].error
    assert clock.waited == [0.5, 1]


def test_a_refusal_is_no_reason_to_repeat(api, web, clock):
    web.answers["POST", "/api/v1/organizations/"] = [(409, {"detail": "taken"})]

    with pytest.raises(RefusedError, match=r"answered with 409: .*taken"):
        api.post("/organizations/", {"name": "x"})

    assert len(web.asked) == 1
    assert clock.waited == []


def test_patience_ends(api, web, clock, monkeypatch):
    web.answers["GET", "/api/v1/runners/"] = [(0, None)]
    monkeypatch.setattr("live_update.api._PATIENCE", 0)

    with pytest.raises(CheckError, match="GET /runners/ had no answer"):
        api.get("/runners/")


def test_an_empty_answer_is_one(api, web):
    web.answers["PUT", "/api/v1/selection/"] = [(200, None)]

    assert api.call("PUT", "/selection/", {"account_id": "a"}) is None
