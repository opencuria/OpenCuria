"""Signed provider requests and error classification, all mocked."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from push_proxy.config import Settings
from push_proxy.providers import (
    APNsClient,
    ApnsNotification,
    FCMClient,
    provider_client,
)

from .conftest import ANDROID_APP

NOTIFICATION = ApnsNotification(
    token="ab" * 32,
    environment="production",
    topic="com.opencuria.mobile",
    push_type="alert",
    priority=10,
    expiration=0,
    payload=b"{}",
)


def run(coroutine):
    return asyncio.run(coroutine)


def apns(settings: Settings, http: httpx.AsyncClient, **options) -> APNsClient:
    assert settings.apns is not None
    return APNsClient(settings.apns, http, **options)


def fcm(settings: Settings, http: httpx.AsyncClient, **options) -> FCMClient:
    assert settings.fcm is not None
    return FCMClient(settings.fcm, http, **options)


async def apns_send(settings, handler, **overrides):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = apns(settings, http)
        notification = dataclasses.replace(NOTIFICATION, **overrides)
        return [await client.send(notification), await client.send(notification)]


def test_apns_signs_with_the_team_key_and_reuses_the_token(settings, provider_keys):
    observed = []

    def handle(request):
        observed.append(request)
        return httpx.Response(200)

    results = run(apns_send(settings, handle))
    assert [result.status for result in results] == ["sent", "sent"]
    authorization = observed[0].headers["authorization"].split(" ")[1]
    key = serialization.load_pem_private_key(provider_keys["apns"].encode(), None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    claims = jwt.decode(authorization, key.public_key(), algorithms=["ES256"])
    assert claims["iss"] == "TEAM123456"
    assert jwt.get_unverified_header(authorization)["kid"] == "KEY1234567"
    assert observed[1].headers["authorization"] == observed[0].headers["authorization"]
    assert "apns-collapse-id" not in observed[0].headers


def test_apns_refreshes_an_expired_provider_token(settings):
    responses = iter(
        [
            httpx.Response(403, json={"reason": "ExpiredProviderToken"}),
            httpx.Response(200),
        ]
    )
    observed = []

    def handle(request):
        observed.append(request.headers["authorization"])
        return next(responses)

    first, second = run(apns_send(settings, handle))
    assert first.status == "retry"
    assert second.status == "sent"


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        (410, "ExpiredToken", "unregistered"),
        (400, "DeviceTokenNotForTopic", "unregistered"),
        (413, "PayloadTooLarge", "failed"),
        (500, "InternalServerError", "retry"),
    ],
)
def test_apns_classification(settings, status, reason, expected):
    result, _ = run(
        apns_send(settings, lambda r: httpx.Response(status, json={"reason": reason}))
    )
    assert result.status == expected


async def fcm_send(settings, handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = fcm(settings, http)
        return [
            await client.send(token="fcm", app_id=ANDROID_APP, data={}, ttl=1)
            for _ in range(2)
        ]


def test_fcm_caches_the_oauth_token(settings):
    observed = []

    def handle(request):
        observed.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(
                200, json={"access_token": "oauth", "expires_in": 3600}
            )
        return httpx.Response(200, json={})

    assert [r.status for r in run(fcm_send(settings, handle))] == ["sent", "sent"]
    assert [r.url.host for r in observed].count("oauth2.googleapis.com") == 1
    assert (
        str(observed[1].url)
        == "https://fcm.googleapis.com/v1/projects/opencuria-test/messages:send"
    )
    assert observed[1].headers["authorization"] == "Bearer oauth"


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (404, {"details": [{"errorCode": "UNREGISTERED"}]}, "unregistered"),
        (
            400,
            {"details": [{"fieldViolations": [{"field": "message.token"}]}]},
            "unregistered",
        ),
        (400, {"details": [{"errorCode": "INVALID_ARGUMENT"}]}, "failed"),
        (403, {"details": [{"errorCode": "SENDER_ID_MISMATCH"}]}, "failed"),
        (429, {"details": [{"errorCode": "QUOTA_EXCEEDED"}]}, "retry"),
        (503, {}, "retry"),
    ],
)
def test_fcm_never_drops_devices_for_configuration_errors(
    settings, status, error, expected
):
    def handle(request):
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "oauth"})
        return httpx.Response(
            status, json={"error": error}, headers={"retry-after": "7"}
        )

    result, _ = run(fcm_send(settings, handle))
    assert result.status == expected
    if expected == "retry":
        assert result.retry_after == 7


def test_fcm_renews_a_rejected_oauth_token_on_retry(settings):
    tokens = []

    def handle(request):
        if request.url.host == "oauth2.googleapis.com":
            tokens.append(f"oauth-{len(tokens)}")
            return httpx.Response(200, json={"access_token": tokens[-1]})
        if request.headers["authorization"] == "Bearer oauth-0":
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        return httpx.Response(200, json={})

    first, second = run(fcm_send(settings, handle))
    assert (first.status, first.code) == ("retry", "fcm_401")
    assert second.status == "sent"
    assert tokens == ["oauth-0", "oauth-1"]


def test_fcm_auth_failures_are_not_device_errors(settings):
    def handle(request):
        return httpx.Response(400, content=json.dumps({"error": "invalid_grant"}))

    result, _ = run(fcm_send(settings, handle))
    assert (result.status, result.code) == ("failed", "fcm_auth_failed")


def test_fcm_backs_off_after_an_auth_failure(settings):
    now = [1_000_000.0]
    token_requests = []

    def handle(request):
        if request.url.host == "oauth2.googleapis.com":
            token_requests.append(request)
            if len(token_requests) == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={"access_token": "oauth"})
        return httpx.Response(200, json={})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = fcm(settings, http, clock=lambda: now[0])
            first = await client.send(token="fcm", app_id=ANDROID_APP, data={}, ttl=1)
            now[0] += 10
            second = await client.send(token="fcm", app_id=ANDROID_APP, data={}, ttl=1)
            now[0] += 25
            third = await client.send(token="fcm", app_id=ANDROID_APP, data={}, ttl=1)
            return first, second, third

    first, second, third = run(scenario())
    assert (first.status, first.retry_after) == ("retry", 30)
    assert (second.status, second.retry_after) == ("retry", 20)
    assert third.status == "sent"
    assert len(token_requests) == 2


def test_a_late_rejection_does_not_renew_the_token_again(settings):
    """Apple refuses frequent renewals; only the rejected token is replaced."""
    seen: list[str] = []
    late_gate = asyncio.Event()

    async def handle(request):
        authorization = request.headers["authorization"]
        seen.append(authorization)
        if authorization == seen[0]:
            if seen.count(authorization) == 1:
                await late_gate.wait()
            return httpx.Response(403, json={"reason": "ExpiredProviderToken"})
        return httpx.Response(200)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = apns(settings, http)
            late = asyncio.create_task(client.send(NOTIFICATION))
            await asyncio.sleep(0.01)
            early = await client.send(NOTIFICATION)
            fresh = await client.send(NOTIFICATION)
            late_gate.set()
            await late
            after = await client.send(NOTIFICATION)
            return late.result(), early, fresh, after

    late, early, fresh, after = run(scenario())
    assert (late.status, early.status) == ("retry", "retry")
    assert (fresh.status, after.status) == ("sent", "sent")
    assert len(set(seen)) == 2


def test_provider_connections_stay_open_between_live_activity_updates(monkeypatch):
    """Connecting anew costs a push several round trips to the provider."""
    connections = []

    async def answer(reader, writer):
        connections.append(writer)
        with contextlib.suppress(asyncio.IncompleteReadError):
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")
        writer.close()

    async def pushes_after(*pauses: float) -> int:
        monotonic = time.monotonic
        async with (
            await asyncio.start_server(answer, "127.0.0.1", 0) as server,
            provider_client() as http,
        ):
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            await http.get(url)
            passed = 0.0
            for pause in pauses:
                passed += pause
                monkeypatch.setattr(
                    time, "monotonic", lambda passed=passed: monotonic() + passed
                )
                await http.get(url)
        return len(connections)

    assert run(pushes_after(10, 60)) == 1
    connections.clear()
    assert run(pushes_after(100)) == 2
