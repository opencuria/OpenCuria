"""The push proxy client: VAPID signing, answers, limits and failures."""

import asyncio
import json
from dataclasses import replace

import httpx
import jwt
import pytest

from apps.notifications.configuration import get_push_settings
from apps.notifications.policy import CLAIM_LEASE
from apps.notifications.proxy import (
    MAX_RESPONSE_BYTES,
    REQUEST_SECONDS,
    TOKEN_RENEWAL_SECONDS,
    ProxyMessage,
    PushProxyClient,
)
from apps.notifications.vapid import TOKEN_LIFETIME

from .conftest import PROXY_URL, PUSH_REQUEST

pytestmark = pytest.mark.usefixtures("push_settings")
#: Shaped like the base64url of one aes128gcm record (contract: PushIn.payload).
PAYLOAD = "A" * 200
MESSAGE = ProxyMessage(handle="h", type="alert", payload=PAYLOAD, ttl=900)


def send(handler, message=MESSAGE, count=2):
    def checked(request: httpx.Request):
        PUSH_REQUEST.validate(json.loads(request.content))
        return handler(request)

    async def run():
        client = PushProxyClient(
            httpx.AsyncClient(transport=httpx.MockTransport(checked))
        )
        results = [await client.send(message) for _ in range(count)]
        await client.close()
        return results

    return asyncio.run(run())


def test_client_signs_with_vapid_and_reuses_the_token():
    observed = []

    def handle(request):
        observed.append(request)
        return httpx.Response(200, json={"status": "sent"})

    message = replace(MESSAGE, collapse_id="c")
    assert [r.status for r in send(handle, message)] == ["sent", "sent"]
    request = observed[0]
    assert str(request.url) == f"{PROXY_URL}/v1/push"
    assert json.loads(request.content) == {
        "handle": "h",
        "type": "alert",
        "payload": PAYLOAD,
        "ttl": 900,
        "collapse_id": "c",
    }
    scheme, params = request.headers["authorization"].split(" ", 1)
    values = dict(part.strip().split("=", 1) for part in params.split(","))
    assert scheme == "vapid"
    identity = get_push_settings().identity
    assert values["k"] == identity.public_key
    jwt.decode(
        values["t"],
        identity.private_key.public_key(),
        algorithms=["ES256"],
        audience=PROXY_URL,
    )
    assert observed[1].headers["authorization"] == request.headers["authorization"]


def test_unset_fields_stay_off_the_wire():
    observed = []

    def handle(request):
        observed.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "sent"})

    update = {"handle": "h", "type": "activity_update", "payload": PAYLOAD, "ttl": 0}
    for urgent in (False, True):
        message = ProxyMessage(
            handle="h",
            type="activity_update",
            payload=PAYLOAD,
            ttl=0,
            timestamp=1,
            urgent=urgent,
        )
        send(handle, message, count=1)
    routine, urgent = observed
    assert routine == {**update, "timestamp": 1}
    assert urgent == {**update, "timestamp": 1, "urgent": True}


def test_token_is_renewed_before_it_expires(monkeypatch):
    client = PushProxyClient(httpx.AsyncClient())
    monkeypatch.setattr("apps.notifications.proxy.time.time", lambda: 1_000_000)
    first = client._header()
    renew_at = 1_000_000 + TOKEN_LIFETIME - TOKEN_RENEWAL_SECONDS
    monkeypatch.setattr("apps.notifications.proxy.time.time", lambda: renew_at - 1)
    assert client._header() == first
    monkeypatch.setattr("apps.notifications.proxy.time.time", lambda: renew_at)
    assert client._header() != first


@pytest.mark.parametrize(
    ("status", "body", "expected", "code"),
    [
        (
            410,
            {"error": "unregistered", "provider_code": "apns_unregistered"},
            "invalid",
            "proxy_410_unregistered:apns_unregistered",
        ),
        (410, {"error": "invalid_handle"}, "invalid", "proxy_410_invalid_handle"),
        (429, {"error": "rate_limited"}, "retry", "proxy_429_rate_limited"),
        (
            503,
            {"error": "provider_unavailable"},
            "retry",
            "proxy_503_provider_unavailable",
        ),
        (500, None, "retry", "proxy_500"),
        # A reverse proxy in front of a restarting push proxy.
        (502, None, "retry", "proxy_502"),
        (
            502,
            {"error": "provider_rejected", "provider_code": "apns_403"},
            "failed",
            "proxy_502_provider_rejected:apns_403",
        ),
        (401, {"error": "unauthorized"}, "failed", "proxy_401_unauthorized"),
        (400, {"error": "<script>"}, "failed", "proxy_400_script"),
        (400, ["not", "an", "object"], "failed", "proxy_400"),
        (301, None, "failed", "proxy_301"),
    ],
)
def test_proxy_answers_map_to_outbox_outcomes(status, body, expected, code):
    (result,) = send(
        lambda request: (
            httpx.Response(status, json=body)
            if body is not None
            else httpx.Response(status, text="oops", headers={"location": "/x"})
        ),
        count=1,
    )
    assert (result.status, result.code) == (expected, code)


@pytest.mark.parametrize(
    ("status", "body", "in_doubt"),
    [
        (503, {"provider_code": "provider_no_answer"}, True),
        (503, {"provider_code": "provider_unreachable"}, False),
        # A reverse proxy gave up waiting for the push proxy, or found none.
        (504, None, True),
        (502, None, False),
        # The proxy did not get the whole request, so it sent nothing.
        (408, {"error": "request_timeout"}, False),
    ],
)
def test_a_provider_that_did_not_answer_may_have_delivered(status, body, in_doubt):
    (result,) = send(lambda request: httpx.Response(status, json=body), count=1)
    assert (result.status, result.in_doubt) == ("retry", in_doubt)


def test_redirects_are_not_followed():
    """A redirect is an answer like any other, never a second destination."""
    client = PushProxyClient()
    assert client.client.follow_redirects is False
    asyncio.run(client.close())


def test_oversized_answers_are_not_read_or_parsed():
    body = json.dumps({"error": "x" * MAX_RESPONSE_BYTES}).encode()
    (result,) = send(lambda request: httpx.Response(503, content=body), count=1)
    assert (result.status, result.code) == ("retry", "proxy_503")


@pytest.mark.parametrize(
    ("header", "expected"),
    [("90", 90), ("86400", 900), ("soon", 0), ("-5", 0), (None, 0)],
)
def test_retry_after_is_kept_and_bounded(header, expected):
    headers = {"retry-after": header} if header else {}
    (result,) = send(
        lambda request: httpx.Response(
            429, json={"error": "rate_limited"}, headers=headers
        ),
        count=1,
    )
    assert (result.status, result.retry_after) == ("retry", expected)


@pytest.mark.parametrize(
    ("error", "code", "in_doubt"),
    [
        (httpx.ConnectError("down"), "proxy_unreachable", False),
        (httpx.ConnectTimeout("down"), "proxy_unreachable", False),
        # The proxy got the message and may have passed it on.
        (httpx.ReadTimeout("slow"), "proxy_no_answer", True),
        (httpx.RemoteProtocolError("gone"), "proxy_no_answer", True),
    ],
)
def test_no_answer_leaves_in_doubt_what_the_proxy_did(error, code, in_doubt):
    def fail(request):
        raise error

    (result,) = send(fail, count=1)
    assert (result.status, result.code, result.in_doubt) == ("retry", code, in_doubt)


def test_disabled_proxy(settings):
    def fail(request):
        raise AssertionError("Nothing is sent")

    settings.PUSH_PROXY_URL = ""
    assert send(fail, count=1)[0].code == "proxy_disabled"


def test_slow_proxy_ends_within_the_request_budget(monkeypatch):
    """A slow answer cannot outlive the lease and cause a second attempt."""
    assert CLAIM_LEASE.total_seconds() > REQUEST_SECONDS
    monkeypatch.setattr("apps.notifications.proxy.REQUEST_SECONDS", 0.05)

    async def stall(request):
        await asyncio.sleep(5)

    (result,) = send(stall, count=1)
    assert (result.status, result.code) == ("retry", "proxy_timeout")
    assert result.in_doubt
