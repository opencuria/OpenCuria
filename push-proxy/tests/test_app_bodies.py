"""Request bodies: size limits, incomplete bodies and the error details they get."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence

import pytest
from starlette.types import Message

from push_proxy import app as app_module
from push_proxy.app import (
    PUSH_BODY_LIMIT,
    REGISTRATION_BODY_LIMIT,
    PushProxy,
    create_app,
)
from push_proxy.config import Settings

from .app_fixtures import (
    EMPTY_OBJECT,
    push,
    raw_post,
    register,
    response_json,
    response_status,
)
from .conftest import APNS_TOKEN, AppClient

LIMITS = [("/v1/registrations", REGISTRATION_BODY_LIMIT), ("/v1/push", PUSH_BODY_LIMIT)]
NOT_AN_OBJECT = {
    "error": "invalid_request",
    "detail": "body: Input should be an object",
}
TOO_LARGE = {"error": "payload_too_large"}


def _post(
    settings: Settings, path: str, messages: Sequence[Message], **options
) -> tuple[int, object]:
    """POST *messages* to a fresh app (body timeout 0.2 s); return status and body."""
    app = create_app(settings)
    app.state.proxy = PushProxy(settings, apns=None, fcm=None)
    run, sent = raw_post(app, path, messages, **options)
    asyncio.run(run())
    return response_status(sent), response_json(sent)


@pytest.fixture(autouse=True)
def short_body_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "BODY_SECONDS", 0.2)


@pytest.mark.parametrize(("path", "limit"), LIMITS)
def test_a_declared_size_above_the_limit_is_refused_before_the_body(
    settings, path, limit
):
    # The client never sends its body: only the declared size can refuse it.
    assert _post(settings, path, [], content_length=limit + 1) == (413, TOO_LARGE)
    timed_out = _post(settings, path, [], content_length=limit)
    assert timed_out == (408, {"error": "request_timeout"})


@pytest.mark.parametrize(("path", "limit"), LIMITS)
def test_a_body_streamed_beyond_the_limit_is_refused(settings, path, limit):
    def chunks(size: int) -> list[Message]:
        body = b"[" + b" " * (size - 2) + b"]"
        return [
            {"type": "http.request", "body": body[:100], "more_body": True},
            {"type": "http.request", "body": body[100:], "more_body": False},
        ]

    within = _post(settings, path, chunks(limit), content_length=None)
    if path == "/v1/push":  # The signature is checked first.
        missing = {"error": "unauthorized", "detail": "Missing VAPID authorization"}
        assert within == (401, missing)
    else:
        assert within == (400, NOT_AN_OBJECT)
    assert _post(settings, path, chunks(limit + 1), content_length=None) == (
        413,
        TOO_LARGE,
    )


@pytest.mark.parametrize(("path", "limit"), LIMITS)
def test_a_body_streamed_beyond_its_declared_size_is_refused(settings, path, limit):
    body = b"{" + b" " * limit + b"}"
    message = {"type": "http.request", "body": body, "more_body": False}
    assert _post(settings, path, [message], content_length=2) == (413, TOO_LARGE)


@pytest.mark.parametrize(("path", "_limit"), LIMITS)
def test_a_client_that_disconnects_mid_body_gets_an_error(settings, path, _limit):
    messages = [
        {"type": "http.request", "body": b"{", "more_body": True},
        {"type": "http.disconnect"},
    ]
    incomplete = {"error": "invalid_request", "detail": "Incomplete body"}
    assert _post(settings, path, messages) == (400, incomplete)


def test_requests_without_a_peer_address_are_served(settings):
    assert _post(settings, "/v1/registrations", [EMPTY_OBJECT], peer=None) == (
        400,
        {"error": "invalid_request", "detail": "platform: Field required"},
    )


async def _chunked(size: int) -> AsyncIterator[bytes]:
    yield b"{" + b" " * (size - 2) + b"}"


def test_bodies_without_a_declared_size_are_read_up_to_the_limit(client, backend):
    for path, limit in LIMITS:
        headers = {"authorization": backend.authorization()}
        within = client.post(path, content=_chunked(limit), headers=headers)
        assert within.status_code == 400, path
        beyond = client.post(path, content=_chunked(limit + 1), headers=headers)
        assert (beyond.status_code, beyond.json()) == (413, TOO_LARGE)


@pytest.mark.parametrize(
    ("overrides", "detail"),
    [
        ({"token": 1234}, "token: Input should be a valid string"),
        ({"platform": ["ios"]}, "platform: Input should be 'ios' or 'android'"),
        ({"unexpected": True}, "unexpected: Extra inputs are not permitted"),
    ],
)
def test_invalid_registrations_name_the_field_and_the_problem(
    client, backend, overrides, detail
):
    response = register(client, backend, **overrides)
    assert response.json() == {"error": "invalid_request", "detail": detail}


def test_invalid_bodies_are_named_as_a_whole(client, backend):
    response = client.post("/v1/registrations", content=b"[1, 2]")
    assert response.json() == NOT_AN_OBJECT
    response = push(client, backend, "handle", timestamp=1)
    assert response.json() == {
        "error": "invalid_request",
        "detail": "body: Value error, Alerts do not take Live Activity dates",
    }
    response = push(client, backend, "handle", ttl=100_000)
    assert response.json() == {
        "error": "invalid_request",
        "detail": "ttl: Input should be less than or equal to 86400",
    }


def test_registrations_for_unserved_apps_name_the_app_and_platform(client, backend):
    response = register(client, backend, app_id="com.attacker.app")
    assert response.json() == {
        "error": "unsupported_app",
        "detail": "This push proxy does not serve com.attacker.app on ios",
    }
    android = register(
        client, backend, platform="android", app_id="com.opencuria.mobile.dev"
    )
    assert android.json()["detail"] == (
        "This push proxy does not serve com.opencuria.mobile.dev on android"
    )


@pytest.mark.parametrize(
    ("authorization", "detail"),
    [
        ("Bearer token", "Use the vapid authorization scheme"),
        ("vapid t=abc", "VAPID authorization needs t and k"),
    ],
)
def test_unauthorized_pushes_say_why(client, backend, authorization, detail):
    response = push(client, backend, "handle", authorization=authorization)
    assert response.json() == {"error": "unauthorized", "detail": detail}
    assert json.dumps(APNS_TOKEN) not in response.text


def test_an_expired_signature_is_judged_by_the_proxy_clock(settings, backend):
    """The proxy's clock, not the wall clock, decides whether a token expired."""
    later = time.time() + 7200
    app = create_app(settings, clock=lambda: later)
    with AppClient(app) as client:
        response = push(client, backend, "handle")
    assert response.json() == {
        "error": "unauthorized",
        "detail": "VAPID token expired or valid for too long",
    }
