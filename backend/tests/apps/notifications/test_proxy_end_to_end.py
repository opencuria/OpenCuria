"""The one end-to-end test of the backend with the real push proxy (``push-proxy/``).

The protocol itself is the contract in ``contracts/push`` (test_proxy_contract.py
here, push-proxy/tests/test_contract.py there). This test adds what a document
cannot show: VAPID signatures the proxy verifies, ciphertext it accepts and the
provider requests it builds, decrypted like the app does. It runs the proxy app
from this checkout in process with a recording provider network; the proxy's
dependencies come with the backend's (Starlette through ``mcp``).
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
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from asgiref.sync import sync_to_async
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from apps.notifications.configuration import get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.proxy import PushProxyClient
from apps.notifications.services.activities import ActivityDelivery
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService

from .conftest import (
    PROXY_URL,
    activity_encryption,
    end_run,
    mark_read,
    registration,
    show_activity,
)

PUSH_PROXY_ROOT = Path(__file__).resolve().parents[4] / "push-proxy"
APP_ID = "com.opencuria.mobile"
APNS_TOKEN = "ab" * 32
ACTIVITY_TOKEN = "cd" * 32
START_TOKEN = "ef" * 32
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

    def deliveries(self) -> list[tuple[str, Any, httpx.Headers]]:
        """Each provider request: its URL path, JSON body and headers."""
        return [
            (request.url.path, json.loads(request.content), request.headers)
            for request in self.to_providers
            if request.url.host != "oauth2.googleapis.com"
        ]


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(
        self, inner: httpx.AsyncBaseTransport, log: list[httpx.Request]
    ) -> None:
        self.inner = inner
        self.log = log

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.log.append(request)
        return await self.inner.handle_async_request(request)


@asynccontextmanager
async def running_proxy(
    env: dict[str, str], network: Network
) -> AsyncGenerator[httpx.AsyncClient]:
    """Start the proxy app (with its lifespan) and return a client for it."""
    settings = push_proxy("config").load_settings(env)
    app = push_proxy("app").create_app(
        settings, transport=httpx.MockTransport(network.provider)
    )
    transport = RecordingTransport(httpx.ASGITransport(app=app), network.to_proxy)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=PROXY_URL) as http,
    ):
        yield http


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


@pytest.mark.parametrize(
    "backend_url", [PROXY_URL, "HTTPS://Push.Example.Test:443/"], ids=["same", "alias"]
)
@pytest.mark.django_db(transaction=True)
def test_alerts_and_live_activities_reach_the_device_through_the_proxy(
    clock, setup, device_keys, activity_keys, proxy_env, settings, backend_url
):
    """Register, deliver and decrypt end to end; the proxy never sees plaintext."""
    org, user, _, session, message = setup
    settings.PUSH_PROXY_URL = backend_url
    network = Network()

    async def scenario() -> MobileDevice:
        async with running_proxy(proxy_env, network) as http:
            alert = await proxy_handle(http)
            start = await proxy_handle(http, kind="activity", token=START_TOKEN)
            activity = await proxy_handle(http, kind="activity", token=ACTIVITY_TOKEN)
            device = await sync_to_async(NotificationService().register)(
                user,
                org.id,
                uuid.uuid4(),
                registration(
                    device_keys,
                    push_handle=alert,
                    remote_start_handle=start,
                    **activity_encryption(activity_keys),
                ),
            )
            proxy = PushProxyClient(http)

            async def deliver_after(**duration: float) -> None:
                clock.advance(**duration)
                for service in (NotificationDelivery(proxy), ActivityDelivery(proxy)):
                    while attempt := await service.next_attempt():
                        await attempt

            # The app stays closed while a run goes on: the server starts one.
            await deliver_after(minutes=1)
            await sync_to_async(show_activity)(device, activity)
            await deliver_after(seconds=1)
            await sync_to_async(end_run)(message)
            await deliver_after(seconds=1)
            await deliver_after(seconds=10)
            # Read on any client: the checked-off run leaves, the activity ends.
            await sync_to_async(mark_read)(session)
            await deliver_after(minutes=3)
            return device

    device = asyncio.run(scenario())
    (started, running, checked_off, alert, end) = network.deliveries()
    _assert_started(started, activity_keys)
    assert running[2]["apns-push-type"] == "liveactivity"
    assert [push[0] for push in (running, checked_off, end)] == [
        f"/3/device/{ACTIVITY_TOKEN}"
    ] * 3
    # What the user waits for reaches the activity as fast as its alert.
    priorities = [push[2]["apns-priority"] for push in (running, checked_off, end)]
    assert priorities == ["10", "10", "10"]
    state = running[1]["aps"]["content-state"]
    assert activity_keys.open(state["props"])["activeCount"] == 1
    assert alert[2]["apns-push-type"] == "alert"
    assert alert[2]["apns-topic"] == APP_ID
    assert device_keys.open(alert[1]["enc"])["title"] == "Agent finished"
    _assert_checked_off(
        checked_off, activity_keys, org=org, device=device, session=session
    )
    _assert_ended(end, activity_keys)
    _assert_nothing_readable(network, session)


@pytest.mark.django_db(transaction=True)
def test_android_gets_the_activity_as_a_silent_encrypted_message(
    clock, setup, device_keys, proxy_env
):
    """No notification block: only the app can decide to show or say something."""
    org, user, _, session, _ = setup
    network = Network()

    async def scenario() -> None:
        async with running_proxy(proxy_env, network) as http:
            handle = await proxy_handle(http, platform="android", token=FCM_TOKEN)
            await sync_to_async(NotificationService().register)(
                user,
                org.id,
                uuid.uuid4(),
                registration(device_keys, platform="android", push_handle=handle),
            )
            attempt = await ActivityDelivery(PushProxyClient(http)).next_attempt()
            assert attempt is not None
            await attempt

    asyncio.run(scenario())
    ((_, body, _),) = network.deliveries()
    message = body["message"]
    assert message["token"] == FCM_TOKEN
    assert "notification" not in message
    assert message["android"]["priority"] == "high"
    assert "collapse_key" not in message["android"]
    assert set(message["data"]) == {"enc"}
    content = device_keys.open(message["data"]["enc"])
    assert content["type"] == "opencuria.live-activity"
    assert content["state"]["activities"][0]["title"] == "Build feature"
    _assert_nothing_readable(network, session)


def _assert_nothing_readable(network: Network, session) -> None:
    """Neither the proxy nor Apple or Google learns what the runs are about."""
    wire = b"".join(r.content for r in network.to_proxy + network.to_providers)
    assert wire
    for secret in (b"Build feature", b"Push workspace", str(session.id).encode()):
        assert secret not in wire


def _assert_started(push, keys) -> None:
    """The push-to-start token starts the activity, showing the going run."""
    path, body, headers = push
    aps = body["aps"]
    assert path == f"/3/device/{START_TOKEN}"
    assert headers["apns-topic"] == f"{APP_ID}.push-type.liveactivity"
    assert headers["apns-priority"] == "10"
    assert aps["event"] == "start"
    assert aps["attributes-type"] == "LiveActivityAttributes"
    started = keys.open(aps["content-state"]["props"])
    assert (started["activeCount"], started["finishedCount"]) == (1, 0)


def _assert_checked_off(push, keys, *, org, device, session) -> None:
    """A finished run stays on the activity, checked off, until it is read."""
    _, body, headers = push
    aps = body["aps"]
    assert headers["apns-topic"] == f"{APP_ID}.push-type.liveactivity"
    assert aps["event"] == "update"
    # It shows the last state until the next one, however late that comes.
    assert "stale-date" not in aps
    assert "dismissal-date" not in aps
    snapshot = keys.open(aps["content-state"]["props"])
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
                "startedAt": snapshot["activities"][0]["startedAt"],
                "finishedAt": snapshot["activities"][0]["finishedAt"],
                "stepsDone": None,
                "stepsTotal": None,
            }
        ],
        "updatedAt": snapshot["updatedAt"],
        "staleAt": None,
        "dismissedAt": None,
    }
    assert snapshot["activities"][0]["finishedAt"].endswith("Z")


def _assert_ended(push, keys) -> None:
    """Read everywhere, the activity ends and is dismissed at once."""
    _, body, headers = push
    aps = body["aps"]
    assert headers["apns-topic"] == f"{APP_ID}.push-type.liveactivity"
    assert aps["event"] == "end"
    assert aps["dismissal-date"] == aps["timestamp"]
    ended = keys.open(aps["content-state"]["props"])
    assert (ended["activeCount"], ended["finishedCount"]) == (0, 0)
    assert ended["activities"] == []
