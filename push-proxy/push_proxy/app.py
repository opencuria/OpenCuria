"""HTTP API: apps register native tokens, backends send encrypted messages.

The proxy never sees notification content. Every provider payload is built
here from a fixed template plus the backend's ciphertext, so a backend cannot
make the proxy show plaintext either.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Literal

import httpx
import structlog
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .config import Settings, load_settings
from .encoding import decode_server_key, server_key_thumbprint
from .handles import Destination, HandleSealer
from .logs import content_blind_logger
from .providers import (
    APNsClient,
    ApnsNotification,
    FCMClient,
    ProviderResult,
    provider_client,
)
from .ratelimit import (
    ConcurrencyLimiter,
    RateLimiter,
    RecentKeys,
    client_address,
    client_key,
    network_key,
)
from .schemas import (
    ERROR_STATUS,
    MAX_EPOCH,
    PAYLOAD_LIMIT,
    ErrorCode,
    ErrorOut,
    MessageType,
    PushIn,
    PushOut,
    RegistrationIn,
    RegistrationOut,
)
from .vapid import Sender, VapidError, authenticate

log = structlog.get_logger(__name__)

REGISTRATION_BODY_LIMIT = 8 * 1024
PUSH_BODY_LIMIT = 16 * 1024
APNS_PAYLOAD_LIMIT = 4096
FCM_DATA_LIMIT = 4000
# A client sends its whole body within this time or gets 408: slow bodies must
# not hold connections (uvicorn and a streaming reverse proxy wait forever).
BODY_SECONDS = 5
# Requests one client address (IPv6: /64) or network (/24, /48) may have open.
IN_FLIGHT_PER_CLIENT = 32
IN_FLIGHT_PER_NETWORK = 256
# One delivery, including a provider token refresh, ends within this time (the
# provider HTTP client's own timeouts usually end it sooner), before the
# backend's 20 second timeout, so it never retries a message still in flight.
DELIVERY_TIMEOUT = 15
# A handle the provider called unregistered gets 410 without asking it again
# until the app registers its token anew.
UNREGISTERED_SECONDS = 24 * 3600
# Shown only if the app cannot decrypt in time (for example before first unlock).
ALERT_FALLBACK = {"title": "OpenCuria", "body": "New agent activity"}
# The app's Live Activity decodes {"name", "props"} content state
# (mobile/modules/opencuria-push/ios/Shared/AgentActivityState.swift).
LIVE_ACTIVITY_NAME = "OpenCuriaAgentActivity"
# Push-to-start names the app's attributes type, declared in the same file; its
# one attribute stays unset.
LIVE_ACTIVITY_ATTRIBUTES_TYPE = "LiveActivityAttributes"
# iOS requires an alert to start a Live Activity and makes the phone vibrate
# with it, sound or not; the text is content-free.
ACTIVITY_START_ALERT = {"title": "OpenCuria", "body": "Agent activity"}
_ACTIVITY_EVENTS: dict[MessageType, str] = {
    "activity_start": "start",
    "activity_update": "update",
    "activity_end": "end",
}
LIVE_ACTIVITY_COLLAPSE_ID = "opencuria-agent-activity"


class ApiError(Exception):
    """A JSON error response with a stable machine-readable code.

    The code decides the HTTP status (``ERROR_STATUS``, part of the contract).
    """

    def __init__(
        self,
        code: ErrorCode,
        detail: str | None = None,
        *,
        retry_after: int | None = None,
        provider_code: str = "",
    ) -> None:
        super().__init__(code)
        self.status = ERROR_STATUS[code]
        self.code: ErrorCode = code
        self.detail = detail
        self.retry_after = retry_after
        self.provider_code = provider_code

    def response(self) -> JSONResponse:
        """Render without echoing any request data."""
        body = ErrorOut(
            error=self.code, detail=self.detail or "", provider_code=self.provider_code
        )
        headers = {"retry-after": str(self.retry_after)} if self.retry_after else None
        return JSONResponse(
            body.model_dump(exclude_defaults=True),
            status_code=self.status,
            headers=headers,
        )


def _validation_detail(error: ValidationError) -> str:
    """Field paths and messages only; pydantic inputs may contain tokens."""
    first = error.errors(include_input=False, include_url=False)[0]
    location = ".".join(str(part) for part in first["loc"]) or "body"
    return f"{location}: {first['msg']}"


async def _read_body(request: Request, limit: int) -> bytes:
    """Read the body, at most *limit* bytes, received within BODY_SECONDS."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise ApiError("payload_too_large")
    body = bytearray()

    async def receive() -> None:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise ApiError("payload_too_large")

    try:
        await asyncio.wait_for(receive(), BODY_SECONDS)
    except asyncio.TimeoutError:
        raise ApiError("request_timeout") from None
    except ClientDisconnect:
        raise ApiError("invalid_request", "Incomplete body") from None
    return bytes(body)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


class PushProxy:
    """Registration and delivery rules, independent of the HTTP framework."""

    def __init__(
        self,
        settings: Settings,
        *,
        apns: APNsClient | None,
        fcm: FCMClient | None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.sealer = HandleSealer(settings.handle_keys)
        self.apns = apns
        self.fcm = fcm
        self.clock = clock
        # Admission, before the body is read and the signature checked: keys are
        # free, addresses are not. Generous per IP: mobile carriers put many
        # phones behind one; each network gets ten times its addresses' limit.
        self.registrations = RateLimiter(rate=2, burst=60)
        self.registration_networks = RateLimiter(rate=20, burst=600)
        self.push_clients = RateLimiter(rate=100, burst=1000)
        self.push_networks = RateLimiter(rate=1000, burst=10_000)
        self.client_requests = ConcurrencyLimiter(IN_FLIGHT_PER_CLIENT)
        self.network_requests = ConcurrencyLimiter(IN_FLIGHT_PER_NETWORK)
        # After authentication.
        self.senders = RateLimiter(rate=50, burst=500)
        self.handles = RateLimiter(rate=1, burst=30)
        self.unregistered = RecentKeys(UNREGISTERED_SECONDS)

    @contextlib.contextmanager
    def admit(
        self, endpoint: Literal["registration", "push"], client: str
    ) -> Generator[None, None, None]:
        """Admit one request of *client* before its body is read, or raise 429.

        It needs a free in-flight slot and a rate-limit token of the client's
        address and network, so one party can neither hold the proxy's
        connections nor queue unbounded work.
        """
        address, network = client_key(client), network_key(client)
        slots = ((self.client_requests, address), (self.network_requests, network))
        buckets = {
            "registration": (
                (self.registrations, address),
                (self.registration_networks, network),
            ),
            "push": ((self.push_clients, address), (self.push_networks, network)),
        }[endpoint]
        taken: list[tuple[ConcurrencyLimiter, str]] = []
        try:
            for slot, key in slots:
                if not slot.acquire(key):
                    raise ApiError("rate_limited", retry_after=1)
                taken.append((slot, key))
            for bucket, key in buckets:
                retry_after = bucket.acquire(key)
                if retry_after:
                    raise ApiError("rate_limited", retry_after=retry_after)
            yield
        finally:
            for slot, key in taken:
                slot.release(key)

    def register(self, body: bytes) -> RegistrationOut:
        """Seal a native token for the backend whose key the app supplies."""
        try:
            registration = RegistrationIn.model_validate_json(body)
        except ValidationError as error:
            raise ApiError("invalid_request", _validation_detail(error)) from None
        if registration.app_id not in self.settings.app_ids(registration.platform):
            raise ApiError(
                "unsupported_app",
                f"This push proxy does not serve {registration.app_id} "
                f"on {registration.platform}",
            )
        handle = self.sealer.seal(
            Destination(
                platform=registration.platform,
                app_id=registration.app_id,
                environment=registration.environment,
                kind=registration.kind,
                token=registration.token,
                server=server_key_thumbprint(
                    decode_server_key(registration.server_key)
                ),
            )
        )
        # A reinstalled app may get its old token back.
        self.unregistered.discard(_hash(handle))
        log.debug(
            "push_registration",
            platform=registration.platform,
            kind=registration.kind,
        )
        return RegistrationOut(handle=handle)

    async def push(self, body: bytes, authorization: str | None) -> None:
        """Deliver one ciphertext; raise ApiError for anything but success."""
        sender, message = self._authenticate(body, authorization)
        destination, handle_key = self._destination(sender, message)
        try:
            result = await asyncio.wait_for(
                self._send(destination, message), DELIVERY_TIMEOUT
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            result = ProviderResult("retry", "provider_unreachable")
        except (httpx.TransportError, asyncio.TimeoutError):
            # The provider may have taken the message all the same.
            result = ProviderResult("retry", "provider_no_answer")
        # Unregistered devices are routine; only other failures need attention.
        log_event = {"sent": log.debug, "unregistered": log.info}.get(
            result.status, log.warning
        )
        log_event(
            "push_delivery",
            platform=destination.platform,
            type=message.type,
            status=result.status,
            code=result.code,
            sender=sender.thumbprint[:8],
        )
        self._settle(result, handle_key)

    def _authenticate(
        self, body: bytes, authorization: str | None
    ) -> tuple[Sender, PushIn]:
        """Return the VAPID-signed sender and its message, within its rate limit."""
        try:
            sender = authenticate(authorization, self.settings.public_url, self.clock())
        except VapidError as error:
            raise ApiError("unauthorized", str(error)) from None
        try:
            message = PushIn.model_validate_json(body)
        except ValidationError as error:
            raise ApiError("invalid_request", _validation_detail(error)) from None
        retry_after = self.senders.acquire(sender.thumbprint)
        if retry_after:
            raise ApiError("rate_limited", retry_after=retry_after)
        return sender, message

    def _destination(self, sender: Sender, message: PushIn) -> tuple[Destination, str]:
        """Return the handle's destination and rate-limit key, if *sender* may use it."""
        destination = self.sealer.open(message.handle)
        # A foreign handle looks exactly like a forged one: no existence oracle.
        if destination is None or destination.server != sender.thumbprint:
            raise ApiError("invalid_handle")
        if (destination.kind == "alert") != (message.type == "alert"):
            raise ApiError("wrong_handle_kind")
        if destination.app_id not in self.settings.app_ids(destination.platform):
            raise ApiError("unsupported_app")
        handle_key = _hash(message.handle)
        # Fake tokens cost one provider request per registration, not per push.
        if self.unregistered.contains(handle_key):
            raise ApiError("unregistered", provider_code="recently_unregistered")
        retry_after = self.handles.acquire(handle_key)
        if retry_after:
            raise ApiError("rate_limited", retry_after=retry_after)
        return destination, handle_key

    def _settle(self, result: ProviderResult, handle_key: str) -> None:
        """Return on success; otherwise raise the error the backend acts on."""
        if result.status == "sent":
            return
        if result.status == "unregistered":
            self.unregistered.add(handle_key)
            raise ApiError("unregistered", provider_code=result.code)
        if result.status == "retry":
            raise ApiError(
                "provider_unavailable",
                retry_after=result.retry_after or 30,
                provider_code=result.code,
            )
        raise ApiError("provider_rejected", provider_code=result.code)

    async def _send(self, destination: Destination, message: PushIn) -> ProviderResult:
        if destination.platform == "android":
            return await self._send_fcm(destination, message)
        if self.apns is None:
            raise ApiError("unsupported_app")
        notification = _apns_notification(destination, message, int(self.clock()))
        if len(notification.payload) > APNS_PAYLOAD_LIMIT:
            raise ApiError("payload_too_large")
        return await self.apns.send(notification)

    async def _send_fcm(
        self, destination: Destination, message: PushIn
    ) -> ProviderResult:
        if self.fcm is None:
            raise ApiError("unsupported_app")
        data = {"enc": message.payload}
        if len(_fcm_data_json(data)) > FCM_DATA_LIMIT:
            raise ApiError("payload_too_large")
        return await self.fcm.send(
            token=destination.token,
            app_id=destination.app_id,
            data=data,
            ttl=message.ttl,
        )


def _fcm_data_json(data: dict[str, str]) -> str:
    """Return the FCM data message as FCM measures it."""
    return json.dumps(data, separators=(",", ":"))


def payload_budget(message_type: MessageType) -> int:
    """Return the longest ciphertext of *message_type* every provider accepts.

    The provider templates frame the ciphertext with a fixed text; dates count
    at their largest value (the alert template has none). Part of the contract
    document (``contract.py``).
    """
    framed = PushIn.model_construct(
        type=message_type,
        payload="",
        timestamp=MAX_EPOCH,
        stale_date=MAX_EPOCH,
        dismissal_date=MAX_EPOCH if message_type == "activity_end" else None,
    )
    budget = APNS_PAYLOAD_LIMIT - len(_apns_payload(framed))
    if message_type == "alert":  # FCM carries alerts only
        budget = min(budget, FCM_DATA_LIMIT - len(_fcm_data_json({"enc": ""})))
    return min(budget, PAYLOAD_LIMIT)


def _apns_payload(message: PushIn) -> bytes:
    """Return the APNs payload: a fixed template around the ciphertext."""
    if message.type == "alert":
        body: dict[str, object] = {
            "aps": {
                "alert": ALERT_FALLBACK,
                "mutable-content": 1,
                "sound": "default",
            },
            "enc": message.payload,
        }
        return json.dumps(body, separators=(",", ":")).encode()
    aps: dict[str, object] = {
        "timestamp": message.timestamp,
        "event": _ACTIVITY_EVENTS[message.type],
        "content-state": {"name": LIVE_ACTIVITY_NAME, "props": message.payload},
    }
    if message.type == "activity_start":
        aps["attributes-type"] = LIVE_ACTIVITY_ATTRIBUTES_TYPE
        aps["attributes"] = {}
        aps["alert"] = ACTIVITY_START_ALERT
        # iOS 18 issues the new activity's update token only on request.
        aps["input-push-token"] = 1
    if message.stale_date is not None:
        aps["stale-date"] = message.stale_date
    if message.dismissal_date is not None:
        aps["dismissal-date"] = message.dismissal_date
    return json.dumps({"aps": aps}, separators=(",", ":")).encode()


def _apns_notification(
    destination: Destination, message: PushIn, now: int
) -> ApnsNotification:
    """Build the APNs request around the payload of ``_apns_payload``."""
    expiration = now + message.ttl if message.ttl else 0
    if message.type == "alert":
        return ApnsNotification(
            token=destination.token,
            environment=destination.environment,
            topic=destination.app_id,
            push_type="alert",
            priority=10,
            expiration=expiration,
            payload=_apns_payload(message),
            collapse_id=message.collapse_id,
        )
    return ApnsNotification(
        token=destination.token,
        environment=destination.environment,
        topic=f"{destination.app_id}.push-type.liveactivity",
        push_type="liveactivity",
        # Routine updates use the low-priority budget; starting, ending and
        # urgent updates must not be throttled.
        priority=5 if message.type == "activity_update" and not message.urgent else 10,
        expiration=expiration,
        payload=_apns_payload(message),
        collapse_id=LIVE_ACTIVITY_COLLAPSE_ID,
    )


Endpoint = Callable[[Request], Awaitable[JSONResponse]]


def _endpoint(handler: Endpoint) -> Endpoint:
    """Answer every failure with a JSON error code and log no request data."""

    async def endpoint(request: Request) -> JSONResponse:
        try:
            return await handler(request)
        except ApiError as error:
            return error.response()
        except Exception:
            # Only the exception's type is logged, whatever the logging setup:
            # its text may carry device tokens or provider answers.
            logger = content_blind_logger()
            logger.exception("request_failed", path=request.url.path)
            return ApiError("internal_error").response()

    return endpoint


def _client(request: Request) -> str:
    settings: Settings = request.app.state.proxy.settings
    return client_address(
        request.client.host if request.client else "",
        request.headers.getlist("x-forwarded-for"),
        settings.trusted_proxies,
    )


async def _health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


async def _register(request: Request) -> JSONResponse:
    proxy: PushProxy = request.app.state.proxy
    with proxy.admit("registration", _client(request)):
        body = await _read_body(request, REGISTRATION_BODY_LIMIT)
        result = proxy.register(body)
    return JSONResponse(result.model_dump(), status_code=201)


async def _push(request: Request) -> JSONResponse:
    proxy: PushProxy = request.app.state.proxy
    with proxy.admit("push", _client(request)):
        body = await _read_body(request, PUSH_BODY_LIMIT)
        await proxy.push(body, request.headers.get("authorization"))
    return JSONResponse(PushOut().model_dump())


def create_app(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> Starlette:
    """Build the ASGI app; tests inject a mock provider transport."""

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        http = provider_client(transport)
        app.state.proxy = PushProxy(
            settings,
            apns=APNsClient(settings.apns, http, clock) if settings.apns else None,
            fcm=FCMClient(settings.fcm, http, clock) if settings.fcm else None,
            clock=clock,
        )
        try:
            yield
        finally:
            await http.aclose()

    return Starlette(
        routes=[
            Route("/healthz", _endpoint(_health), methods=["GET"]),
            Route("/v1/registrations", _endpoint(_register), methods=["POST"]),
            Route("/v1/push", _endpoint(_push), methods=["POST"]),
        ],
        lifespan=lifespan,
    )


def create_app_from_env() -> Starlette:
    """Uvicorn factory: fail fast on invalid settings."""
    return create_app(load_settings(os.environ))
