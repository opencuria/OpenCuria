"""Delivery: provider requests, payload limits, outcomes, logs and app wiring."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from structlog.testing import capture_logs

from push_proxy.app import (
    APNS_PAYLOAD_LIMIT,
    FCM_DATA_LIMIT,
    LIVE_ACTIVITY_COLLAPSE_ID,
    ApiError,
    PushProxy,
    create_app,
    create_app_from_env,
    payload_budget,
)
from push_proxy.config import load_settings
from push_proxy.encoding import b64url_decode, server_key_thumbprint

from .app_fixtures import handle_for, push
from .conftest import (
    ANDROID_APP,
    APNS_TOKEN,
    FCM_TOKEN,
    IOS_APP,
    AppClient,
    Network,
    ciphertext,
)

ANDROID = {"platform": "android", "app_id": ANDROID_APP, "token": FCM_TOKEN}
TOO_LARGE = {"error": "payload_too_large"}
#: The proxy clock of ``timed_client``, far enough from the wall clock that a
#: component reading the wall clock instead shows.
CLOCK_OFFSET = -1000


def encoded(length: int) -> str:
    """A ciphertext whose base64url text is *length* characters long."""
    value = ciphertext(3 * length // 4)
    assert len(value) == length
    return value


def unverified_claims(token: str) -> dict[str, object]:
    return jwt.decode(token, options={"verify_signature": False})


@pytest.fixture
def now() -> int:
    return int(time.time()) + CLOCK_OFFSET


@pytest.fixture
def timed_client(settings, network, now) -> Iterator[AppClient]:
    """A client of an app whose clock runs CLOCK_OFFSET seconds off."""
    transport = httpx.MockTransport(network.handle)
    app = create_app(settings, transport=transport, clock=lambda: now + 0.5)
    with AppClient(app) as client:
        yield client


def test_alerts_expire_after_their_ttl_by_the_proxy_clock(
    timed_client, backend, network, now
):
    handle = handle_for(timed_client, backend)
    assert push(timed_client, backend, handle, ttl=0).status_code == 200
    assert push(timed_client, backend, handle, ttl=120).status_code == 200

    first, second = network.deliveries
    assert first.headers["apns-expiration"] == "0"  # deliver now or never
    assert second.headers["apns-expiration"] == str(now + 120)
    provider_token = first.headers["authorization"].removeprefix("bearer ")
    assert unverified_claims(provider_token)["iat"] == now


def test_live_activity_updates_go_to_the_device_and_replace_each_other(
    timed_client, backend, network, now
):
    handle = handle_for(timed_client, backend, kind="activity")
    response = push(
        timed_client, backend, handle, type="activity_update", timestamp=1, ttl=60
    )

    assert response.status_code == 200, response.text
    (request,) = network.deliveries
    assert str(request.url) == f"https://api.push.apple.com/3/device/{APNS_TOKEN}"
    assert request.headers["apns-collapse-id"] == LIVE_ACTIVITY_COLLAPSE_ID
    assert request.headers["apns-expiration"] == str(now + 60)


def test_fcm_tokens_are_requested_by_the_proxy_clock(
    timed_client, backend, network, now
):
    handle = handle_for(timed_client, backend, **ANDROID)
    assert push(timed_client, backend, handle).status_code == 200

    oauth, _delivery = network.requests
    (assertion,) = parse_qs(oauth.content.decode())["assertion"]
    assert unverified_claims(assertion)["iat"] == now


def test_alerts_fill_the_apns_payload_up_to_its_limit(client, backend, network):
    handle = handle_for(client, backend)
    largest = encoded(payload_budget("alert"))

    assert push(client, backend, handle, payload=largest).status_code == 200
    assert len(network.deliveries[0].content) == APNS_PAYLOAD_LIMIT
    response = push(client, backend, handle, payload=encoded(len(largest) + 1))
    assert (response.status_code, response.json()) == (413, TOO_LARGE)
    assert len(network.deliveries) == 1


def test_android_alerts_fill_the_fcm_data_up_to_its_limit(client, backend, network):
    handle = handle_for(client, backend, **ANDROID)
    largest = encoded(FCM_DATA_LIMIT - len('{"enc":""}'))

    assert push(client, backend, handle, payload=largest).status_code == 200
    response = push(client, backend, handle, payload=encoded(len(largest) + 1))
    assert (response.status_code, response.json()) == (413, TOO_LARGE)
    (delivery,) = network.deliveries
    assert json.loads(delivery.content)["message"]["data"] == {"enc": largest}


def test_a_tighter_fcm_data_limit_bounds_only_the_alert_budget(monkeypatch):
    """FCM carries alerts only; its limit decides their budget once it is the lower one.

    With today's limits the APNs frame is the larger one, so the FCM bound only
    shows with a smaller FCM limit.
    """
    activities = ("activity_start", "activity_update", "activity_end")
    activity_budgets = [payload_budget(kind) for kind in activities]
    monkeypatch.setattr("push_proxy.app.FCM_DATA_LIMIT", 1000)

    assert payload_budget("alert") == 1000 - len('{"enc":""}')
    assert [payload_budget(kind) for kind in activities] == activity_budgets


def test_a_provider_that_never_answers_is_given_up(settings, backend, monkeypatch):
    monkeypatch.setattr("push_proxy.app.DELIVERY_TIMEOUT", 0.2)

    async def never(_request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError

    with AppClient(
        create_app(settings, transport=httpx.MockTransport(never))
    ) as client:
        response = push(client, backend, handle_for(client, backend))

    assert response.status_code == 503
    assert response.json() == {
        "error": "provider_unavailable",
        "provider_code": "provider_unreachable",
    }
    assert response.headers["retry-after"] == "30"


@pytest.mark.parametrize(
    ("status", "headers", "expected", "error", "retry_after"),
    [
        (410, {}, 410, {"error": "unregistered", "provider_code": "apns_unregistered"}, None),
        (403, {}, 502, {"error": "provider_rejected", "provider_code": "apns_403"}, None),
        (503, {}, 503, {"error": "provider_unavailable", "provider_code": "apns_503"}, "30"),
        (503, {"retry-after": "7"}, 503, {"error": "provider_unavailable", "provider_code": "apns_503"}, "7"),
    ],
)  # fmt: skip
def test_provider_outcomes_carry_the_provider_code(
    client, backend, network, status, headers, expected, error, retry_after
):
    network.apns = lambda _request: httpx.Response(status, headers=headers)
    response = push(client, backend, handle_for(client, backend))

    assert (response.status_code, response.json()) == (expected, error)
    assert response.headers.get("retry-after") == retry_after


def test_deliveries_are_logged_by_outcome(client, backend, network):
    handle = handle_for(client, backend)
    sender = server_key_thumbprint(b64url_decode(backend.server_key))[:8]
    outcomes = [
        (200, "debug", "sent", ""),
        (403, "warning", "failed", "apns_403"),
        (410, "info", "unregistered", "apns_unregistered"),
    ]
    for status, level, result, code in outcomes:
        network.apns = lambda _request, status=status: httpx.Response(status)
        with capture_logs() as logs:
            push(client, backend, handle)
        assert logs == [
            {
                "event": "push_delivery",
                "log_level": level,
                "platform": "ios",
                "type": "alert",
                "status": result,
                "code": code,
                "sender": sender,
            }
        ]


def test_registrations_are_logged_without_the_token(client, backend):
    with capture_logs() as logs:
        handle_for(client, backend, kind="activity")
    assert logs == [
        {
            "event": "push_registration",
            "log_level": "debug",
            "platform": "ios",
            "kind": "activity",
        }
    ]


def test_unexpected_errors_are_logged_with_the_path(client, backend, network):
    def explode(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    network.apns = explode
    handle = handle_for(client, backend)
    with capture_logs() as logs:
        response = push(client, backend, handle)

    assert response.status_code == 500
    assert [(log["event"], log["log_level"], log["path"]) for log in logs] == [
        ("request_failed", "error", "/v1/push")
    ]


@pytest.mark.parametrize("registration", [{}, ANDROID])
def test_a_proxy_without_the_provider_client_refuses_its_platform(
    settings, client, backend, registration
):
    handle = handle_for(client, backend, **registration)
    proxy = PushProxy(settings, apns=None, fcm=None)
    body = json.dumps({"handle": handle, "type": "alert", "payload": ciphertext()})

    with pytest.raises(ApiError) as raised:
        asyncio.run(proxy.push(body.encode(), backend.authorization()))
    assert raised.value.code == "unsupported_app"


def test_apps_served_on_one_platform_only_work_there(client, backend, network):
    handle = handle_for(client, backend, app_id=f"{IOS_APP}.dev")

    assert push(client, backend, handle).status_code == 200
    assert network.deliveries[0].headers["apns-topic"] == f"{IOS_APP}.dev"


def test_handles_of_apps_no_longer_served_are_refused(env, backend, network):
    def app(**changes: str) -> AppClient:
        settings = load_settings({**env, **changes})
        transport = httpx.MockTransport(network.handle)
        return AppClient(create_app(settings, transport=transport))

    with app() as client:
        handle = handle_for(client, backend, app_id=f"{IOS_APP}.dev")
    with app(APNS_APP_IDS=IOS_APP) as client:
        response = push(client, backend, handle)

    assert (response.status_code, response.json()) == (
        422,
        {"error": "unsupported_app"},
    )
    assert not network.deliveries


@pytest.mark.parametrize("provider", ["APNS_", "FCM_"])
def test_only_configured_providers_get_a_client(env, provider):
    configured = {
        key: value for key, value in env.items() if not key.startswith(provider)
    }
    app = create_app(
        load_settings(configured), transport=httpx.MockTransport(Network().handle)
    )
    with AppClient(app):
        proxy: PushProxy = app.state.proxy
        assert (proxy.apns is None, proxy.fcm is None) == (
            provider == "APNS_",
            provider == "FCM_",
        )


def test_each_route_answers_its_method_only(settings):
    with AppClient(create_app(settings)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.post("/healthz").status_code == 405
        assert client.get("/v1/registrations").status_code == 405
        assert client.get("/v1/push").status_code == 405


def test_the_uvicorn_factory_reads_the_environment(env, backend, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    with AppClient(create_app_from_env()) as client:
        assert handle_for(client, backend)
