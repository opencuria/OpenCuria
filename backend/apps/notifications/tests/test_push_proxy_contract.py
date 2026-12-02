"""The backend against the real push proxy (``push-proxy/``) from this checkout.

Protocol rules exist on both sides: the VAPID audience normalization, token
lifetime, ciphertext shape and size, handle format and the meaning of each
proxy answer. These tests run the proxy app in process with a recording
provider network, so a change on one side fails here, not on a phone. The
proxy's dependencies come with the backend's (Starlette through ``mcp``).
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import importlib.util
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock

import httpx
import pytest
from asgiref.sync import sync_to_async
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.core.exceptions import ImproperlyConfigured

from apps.harness.models.sessions import HarnessMessage
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import ConversationEvents
from apps.notifications.configuration import get_push_settings, normalize_proxy_url
from apps.notifications.encryption import (
    ACTIVITY_PADDED_SIZE,
    ALERT_PADDED_SIZE,
    b64url_encode,
    encrypt,
)
from apps.notifications.models import MobileDevice
from apps.notifications.policy import ACTIVITY_STALE_SECONDS
from apps.notifications.proxy import (
    MAX_RESPONSE_BYTES,
    ProxyMessage,
    PushProxyClient,
    classify,
)
from apps.notifications.schemas import (
    HANDLE_MAX_LENGTH,
    ActivityRegistrationIn,
    DeviceRegistrationIn,
)
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from apps.notifications.vapid import TOKEN_LIFETIME, derive_identity

from .conftest import PROXY_URL, deferred_delay, finish, registration

PUSH_PROXY_ROOT = Path(__file__).resolve().parents[4] / "push-proxy"
APP_ID = "com.opencuria.mobile"
APNS_TOKEN = "ab" * 32
ACTIVITY_TOKEN = "cd" * 32
FCM_TOKEN = "fcm:token-" + "x" * 140


def push_proxy(module: str) -> ModuleType:
    """Import ``push_proxy.<module>`` from the checkout without touching sys.path."""
    if "push_proxy" not in sys.modules:
        package = PUSH_PROXY_ROOT / "push_proxy"
        spec = importlib.util.spec_from_file_location(
            "push_proxy",
            package / "__init__.py",
            submodule_search_locations=[str(package)],
        )
        assert spec
        assert spec.loader
        sys.modules["push_proxy"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules["push_proxy"])
    return importlib.import_module(f"push_proxy.{module}")


def _pem(key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture(scope="module")
def proxy_env(tmp_path_factory) -> dict[str, str]:
    """A proxy serving the app on iOS and Android with throwaway provider keys."""
    directory = tmp_path_factory.mktemp("push-proxy")
    apns_key = directory / "apns.p8"
    apns_key.write_text(_pem(ec.generate_private_key(ec.SECP256R1())))
    account = directory / "firebase.json"
    account.write_text(
        json.dumps(
            {
                "project_id": "opencuria-test",
                "client_email": "push@opencuria-test.iam.gserviceaccount.com",
                "private_key": _pem(
                    rsa.generate_private_key(public_exponent=65537, key_size=2048)
                ),
            }
        )
    )
    handle_keys = directory / "handle_keys"
    handle_keys.write_text(base64.b64encode(os.urandom(64)).decode())
    return {
        "PUSH_PROXY_PUBLIC_URL": PROXY_URL,
        "PUSH_PROXY_HANDLE_KEYS_FILE": str(handle_keys),
        "APNS_TEAM_ID": "TEAM123456",
        "APNS_KEY_ID": "KEY1234567",
        "APNS_PRIVATE_KEY_FILE": str(apns_key),
        "APNS_APP_IDS": APP_ID,
        "FCM_SERVICE_ACCOUNT_FILE": str(account),
        "FCM_APP_IDS": APP_ID,
    }


class Network:
    """Records every request: backend to proxy and proxy to Apple or Google."""

    def __init__(self) -> None:
        self.to_proxy: list[httpx.Request] = []
        self.to_providers: list[httpx.Request] = []

    def provider(self, request: httpx.Request) -> httpx.Response:
        self.to_providers.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(
                200, json={"access_token": "oauth", "expires_in": 3600}
            )
        return httpx.Response(200, json={"name": "projects/x/messages/1"})

    def deliveries(self) -> list[tuple[str, dict, httpx.Headers]]:
        return [
            (request.url.host, json.loads(request.content), request.headers)
            for request in self.to_providers
            if request.url.host != "oauth2.googleapis.com"
        ]


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, log: list) -> None:
        self.inner = inner
        self.log = log

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.log.append(request)
        return await self.inner.handle_async_request(request)


@asynccontextmanager
async def running_proxy(
    env: dict[str, str], network: Network
) -> AsyncIterator[httpx.AsyncClient]:
    """Start the proxy app (with its lifespan) and return a client for it."""
    settings = push_proxy("config").load_settings(env)
    providers = httpx.AsyncClient(transport=httpx.MockTransport(network.provider))
    app = push_proxy("app").create_app(settings, client=providers)
    transport = RecordingTransport(httpx.ASGITransport(app=app), network.to_proxy)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url=PROXY_URL) as http:
            yield http
    await providers.aclose()


async def proxy_handle(
    http: httpx.AsyncClient,
    *,
    platform: str = "ios",
    kind: str = "alert",
    token: str = APNS_TOKEN,
    server_key: str | None = None,
) -> str:
    """Register a native token like the app does and return the proxy handle."""
    response = await http.post(
        "/v1/registrations",
        json={
            "platform": platform,
            "app_id": APP_ID,
            "kind": kind,
            "token": token,
            "server_key": server_key or get_push_settings().identity.public_key,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["handle"]


async def drain(delivery: NotificationDelivery) -> None:
    """Deliver every due job, waiting out pushes put back to the next second."""
    while True:
        while await delivery.process_one():
            pass
        delay = await sync_to_async(deferred_delay)()
        if delay is None:
            return
        await asyncio.sleep(delay)


@pytest.mark.parametrize(
    "backend_url", [PROXY_URL, "HTTPS://Push.Example.Test:443/"], ids=["same", "alias"]
)
@pytest.mark.django_db(transaction=True)
def test_alerts_and_live_activities_reach_the_device_through_the_proxy(
    setup, device_keys, proxy_env, settings, backend_url
):
    """Register, deliver and decrypt end to end; the proxy never sees plaintext."""
    org, user, _, session, message = setup
    settings.PUSH_PROXY_URL = backend_url
    network = Network()

    async def scenario() -> MobileDevice:
        async with running_proxy(proxy_env, network) as http:
            alert = await proxy_handle(http)
            activity = await proxy_handle(http, kind="activity", token=ACTIVITY_TOKEN)
            service = NotificationService()
            device = await sync_to_async(service.register)(
                user, org.id, uuid.uuid4(), registration(device_keys, push_handle=alert)
            )
            await sync_to_async(service.register_activity)(
                user,
                org.id,
                device.id,
                ActivityRegistrationIn(push_handle=activity),
            )
            delivery = NotificationDelivery(PushProxyClient(http))
            await drain(delivery)
            session.status = "idle"
            await sync_to_async(session.save)()
            await sync_to_async(finish)(message)
            await sync_to_async(NotificationOutbox().record_finished)(message.id)
            await drain(delivery)
            # Read on any client: the checked-off run leaves, the activity ends.
            reader = ConversationService(events=ConversationEvents(emit=AsyncMock()))
            await sync_to_async(reader.mark_session_read)(session.id)
            await drain(delivery)
            return device

    device = asyncio.run(scenario())
    (running, alert, checked_off, end) = network.deliveries()
    assert running[2]["apns-push-type"] == "liveactivity"
    # A finished run reaches the activity as fast as its alert.
    priorities = [push[2]["apns-priority"] for push in (running, checked_off, end)]
    assert priorities == ["5", "10", "10"]
    state = running[1]["aps"]["content-state"]
    assert device_keys.open(state["props"])["activeCount"] == 1
    assert alert[2]["apns-push-type"] == "alert"
    assert alert[2]["apns-topic"] == APP_ID
    assert device_keys.open(alert[1]["enc"])["title"] == "Agent finished"
    aps = checked_off[1]["aps"]
    assert aps["event"] == "update"
    assert aps["stale-date"] == aps["timestamp"] + ACTIVITY_STALE_SECONDS
    assert "dismissal-date" not in aps
    snapshot = device_keys.open(aps["content-state"]["props"])
    assert snapshot == {
        "organizationId": str(org.id),
        "deviceId": str(device.id),
        "activeCount": 0,
        "finishedCount": 1,
        "activities": [
            {
                "sessionId": str(session.id),
                "workspaceId": str(session.workspace_id),
                "title": "Build feature",
                "workspaceName": "Push workspace",
                "phase": "completed",
                "finishedAt": snapshot["activities"][0]["finishedAt"],
            }
        ],
        "updatedAt": snapshot["updatedAt"],
    }
    assert snapshot["activities"][0]["finishedAt"].endswith("Z")
    aps = end[1]["aps"]
    assert aps["event"] == "end"
    assert aps["dismissal-date"] == aps["timestamp"]
    ended = device_keys.open(aps["content-state"]["props"])
    assert (ended["activeCount"], ended["finishedCount"]) == (0, 0)
    assert ended["activities"] == []
    assert {end[2]["apns-topic"], checked_off[2]["apns-topic"]} == {
        f"{APP_ID}.push-type.liveactivity"
    }
    wire = b"".join(r.content for r in network.to_proxy + network.to_providers)
    for secret in (b"Build feature", b"Push workspace", str(session.id).encode()):
        assert secret not in wire


@pytest.mark.django_db(transaction=True)
def test_android_and_foreign_handles_through_the_proxy(setup, device_keys, proxy_env):
    """FCM gets the same ciphertext; a handle bound to another server is dropped."""
    org, user, _, session, message = setup
    network = Network()
    other_server = derive_identity("another-server").public_key

    async def scenario() -> tuple[MobileDevice, MobileDevice]:
        async with running_proxy(proxy_env, network) as http:
            android = await proxy_handle(http, platform="android", token=FCM_TOKEN)
            foreign = await proxy_handle(http, server_key=other_server)
            service = NotificationService()
            devices = [
                await sync_to_async(service.register)(
                    user,
                    org.id,
                    uuid.uuid4(),
                    registration(
                        device_keys,
                        platform=platform,
                        push_handle=handle,
                        live_activities_enabled=False,
                    ),
                )
                for platform, handle in (("android", android), ("ios", foreign))
            ]
            await sync_to_async(finish)(message)
            await sync_to_async(NotificationOutbox().record_finished)(message.id)
            await drain(NotificationDelivery(PushProxyClient(http)))
            return devices[0], devices[1]

    android_device, foreign_device = asyncio.run(scenario())
    ((host, body, _),) = network.deliveries()
    assert host == "fcm.googleapis.com"
    data = device_keys.open(body["message"]["data"]["enc"])["data"]
    assert data["sessionId"] == str(session.id)
    foreign_device.refresh_from_db()
    assert not foreign_device.encrypted_push_handle
    assert not foreign_device.notifications_enabled
    android_device.refresh_from_db()
    assert android_device.notifications_enabled


@pytest.mark.django_db(transaction=True)
def test_rotating_the_secret_key_makes_devices_register_again(
    setup, device_keys, proxy_env, settings
):
    """Rotation ends sessions and registrations; the app's new handle works."""
    org, user, _, session, message = setup
    network = Network()
    service = NotificationService()

    async def complete(run: HarnessMessage) -> None:
        await sync_to_async(finish)(run)
        await sync_to_async(NotificationOutbox().record_finished)(run.id)

    async def scenario() -> tuple[str, str]:
        async with running_proxy(proxy_env, network) as http:
            device = await sync_to_async(service.register)(
                user,
                org.id,
                uuid.uuid4(),
                registration(
                    device_keys,
                    push_handle=await proxy_handle(http),
                    live_activities_enabled=False,
                ),
            )
            old_key = get_push_settings().identity.public_key
            settings.SECRET_KEY = "rotated-secret-key"
            await complete(message)
            await drain(NotificationDelivery(PushProxyClient(http)))
            assert not await MobileDevice.objects.filter(id=device.id).aexists()
            # Signed in again, the app sees the new server key and registers.
            new_key = (await sync_to_async(service.capabilities)(user, org.id))[
                "server_key"
            ]
            await sync_to_async(service.register)(
                user,
                org.id,
                device.id,
                registration(
                    device_keys,
                    push_handle=await proxy_handle(http, server_key=new_key),
                    live_activities_enabled=False,
                ),
            )
            later = await sync_to_async(HarnessMessage.objects.create)(
                session=session, role="assistant", position=2
            )
            await complete(later)
            await drain(NotificationDelivery(PushProxyClient(http)))
            return old_key, new_key

    old_key, new_key = asyncio.run(scenario())
    assert old_key != new_key
    ((_, body, _),) = network.deliveries()
    assert device_keys.open(body["enc"])["title"] == "Agent finished"


@pytest.mark.django_db(transaction=True)
def test_largest_messages_fit_the_proxy_and_provider_limits(
    setup, device_keys, proxy_env
):
    network = Network()

    def seal(size: int) -> str:
        return encrypt(
            b"x" * size,
            receiver_key=device_keys.public,
            auth_secret=device_keys.auth_secret,
            padded_size=size,
        )

    async def scenario() -> list[str]:
        async with running_proxy(proxy_env, network) as http:
            client = PushProxyClient(http)
            ios = await proxy_handle(http)
            android = await proxy_handle(http, platform="android", token=FCM_TOKEN)
            activity = await proxy_handle(http, kind="activity", token=ACTIVITY_TOKEN)
            messages = [
                ProxyMessage(ios, "alert", seal(ALERT_PADDED_SIZE), collapse_id="c"),
                ProxyMessage(android, "alert", seal(ALERT_PADDED_SIZE)),
                ProxyMessage(
                    activity,
                    "activity_update",
                    seal(ACTIVITY_PADDED_SIZE),
                    timestamp=1,
                    stale_date=2,
                ),
            ]
            return [(await client.send(m)).status for m in messages]

    assert asyncio.run(scenario()) == ["sent", "sent", "sent"]
    limit = push_proxy("app").PUSH_BODY_LIMIT
    longest = len(seal(ACTIVITY_PADDED_SIZE))
    assert HANDLE_MAX_LENGTH + longest + 512 <= limit


def test_both_sides_normalize_the_proxy_origin_alike(proxy_env):
    load_settings = push_proxy("config").load_settings
    config_error = push_proxy("config").ConfigError
    for url in [
        "https://push.opencuria.dev",
        "https://push.opencuria.dev/",
        "HTTPS://Push.OpenCuria.dev",
        "https://push.example.com:443",
        "https://push.example.com:8443/",
        "http://127.0.0.1:8090",
        "http://localhost",
        "http://[::1]:80",
    ]:
        proxy = load_settings({**proxy_env, "PUSH_PROXY_PUBLIC_URL": url})
        assert normalize_proxy_url(url) == proxy.public_url, url
    for url in [
        "http://push.example.com",
        "push.example.com",
        "https://push.example.com/v1",
        "https://user@push.example.com",
        "https://push.example.com:99999",
        "https://push.example.com?x",
        "ftp://push.example.com",
    ]:
        with pytest.raises(ImproperlyConfigured):
            normalize_proxy_url(url)
        with pytest.raises(config_error):
            load_settings({**proxy_env, "PUSH_PROXY_PUBLIC_URL": url})


def test_vapid_tokens_pass_the_proxy_check(push_settings):
    vapid = push_proxy("vapid")
    assert TOKEN_LIFETIME <= vapid.MAX_TOKEN_LIFETIME
    identity = get_push_settings().identity
    header, expires = identity.authorization(PROXY_URL)
    sender = vapid.authenticate(header, PROXY_URL)
    encoding = push_proxy("encoding")
    raw_key = encoding.decode_server_key(identity.public_key)
    assert sender.thumbprint == encoding.server_key_thumbprint(raw_key)
    with pytest.raises(vapid.VapidError):
        vapid.authenticate(header, "https://push.other.test")
    with pytest.raises(vapid.VapidError):
        vapid.authenticate(header, PROXY_URL, now=expires + 120)


def test_proxy_handles_fit_the_backend_contract(device_keys):
    """The longest handle the proxy issues is a valid backend push handle."""
    handles = push_proxy("handles")
    sealer = handles.HandleSealer([os.urandom(64)])
    longest = sealer.seal(
        handles.Destination(
            platform="android",
            app_id="a" * 255,
            environment="production",
            kind="alert",
            token="t" * 4096,
            server="s" * 43,
        )
    )
    assert len(longest) <= HANDLE_MAX_LENGTH
    DeviceRegistrationIn(platform="android", push_handle=longest)
    ActivityRegistrationIn(push_handle=longest)


@pytest.mark.parametrize(
    ("status", "code", "options", "expected"),
    [
        (410, "invalid_handle", {}, ("invalid", 0)),
        (410, "unregistered", {"provider_code": "apns_unregistered"}, ("invalid", 0)),
        (429, "rate_limited", {"retry_after": 2}, ("retry", 2)),
        (503, "provider_unavailable", {"retry_after": 30}, ("retry", 30)),
        (500, "internal_error", {}, ("retry", 0)),
        (502, "provider_rejected", {"provider_code": "apns_400"}, ("failed", 0)),
        (401, "unauthorized", {}, ("failed", 0)),
        (413, "payload_too_large", {}, ("failed", 0)),
        (422, "wrong_handle_kind", {}, ("failed", 0)),
    ],
)
def test_every_proxy_answer_has_one_backend_meaning(status, code, options, expected):
    response = push_proxy("app").ApiError(status, code, "detail", **options).response()
    assert len(response.body) <= MAX_RESPONSE_BYTES
    result = classify(
        response.status_code,
        response.body,
        response.headers.get("retry-after", ""),
    )
    assert (result.status, result.retry_after) == expected
    assert result.code.startswith(f"proxy_{status}_{code}")


def test_ciphertext_is_what_the_proxy_accepts(device_keys):
    push_in = push_proxy("schemas").PushIn
    payload = encrypt(
        b"{}",
        receiver_key=device_keys.public,
        auth_secret=device_keys.auth_secret,
        padded_size=ACTIVITY_PADDED_SIZE,
    )
    push_in.model_validate({"handle": "h", "type": "alert", "payload": payload})
    with pytest.raises(ValueError):
        push_in.model_validate(
            {"handle": "h", "type": "alert", "payload": b64url_encode(b"x" * 200)}
        )
