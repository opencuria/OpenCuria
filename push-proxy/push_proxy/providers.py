"""APNs (HTTP/2, token auth) and FCM (HTTP v1) clients.

Results carry only allowlisted codes; provider response bodies, tokens and
signing material never reach logs or callers.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, Literal, TypeGuard, TypeVar

import httpx
import jwt

from .config import APNsCredentials, FCMCredentials

APNS_HOSTS = {
    "production": "https://api.push.apple.com",
    "sandbox": "https://api.sandbox.push.apple.com",
}
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
GOOGLE_OAUTH_URL = "https://oauth2.googleapis.com/token"
# Apple rejects provider tokens older than an hour and refreshes more often than
# every 20 minutes (TooManyProviderTokenUpdates).
APNS_TOKEN_LIFETIME = 50 * 60
# After a failed OAuth token request, answer from memory instead of asking
# Google again for every message.
FCM_AUTH_BACKOFF = 30
_APNS_UNREGISTERED = {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}
# Connection setup is bounded tighter than reads: an unreachable provider fails
# fast, a slow but working one gets its time.
_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# An idle connection serves the next push: servers space the updates of a Live
# Activity 10 to 60 seconds apart, and connecting to Apple takes twice as long as a
# push. Google and NAT gateways drop connections after about four idle minutes.
_LIMITS = httpx.Limits(
    max_connections=100, max_keepalive_connections=20, keepalive_expiry=90.0
)


def provider_client(
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Return the HTTP/2 client APNs and FCM requests share.

    Tests pass a mock transport; production uses httpx's own.
    """
    return httpx.AsyncClient(
        http2=True, timeout=_TIMEOUT, limits=_LIMITS, transport=transport
    )


@dataclass(frozen=True)
class ApnsNotification:
    """One APNs request: the device, its headers and the final JSON body."""

    token: str
    environment: str
    topic: str
    push_type: Literal["alert", "liveactivity"]
    priority: int
    expiration: int
    payload: bytes
    collapse_id: str | None = None


@dataclass(frozen=True)
class ProviderResult:
    """Outcome of one provider request."""

    status: Literal["sent", "unregistered", "retry", "failed"]
    code: str = ""
    retry_after: int | None = None


def _retry_after(response: httpx.Response) -> int | None:
    try:
        return max(1, min(3600, int(response.headers["retry-after"])))
    except (KeyError, ValueError):
        return None


def _is_json_object(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded JSON value is an object (JSON object keys are strings)."""
    return isinstance(value, dict)


def _is_json_array(value: object) -> TypeGuard[list[object]]:
    """Whether a decoded JSON value is an array."""
    return isinstance(value, list)


def _json(response: httpx.Response) -> dict[str, object]:
    try:
        body: object = response.json()
    except ValueError:
        return {}
    return body if _is_json_object(body) else {}


def _seconds(value: object) -> int:
    """Return a JSON number (or numeric string) as whole seconds, else 0."""
    if not isinstance(value, (int, float, str)):
        return 0
    try:
        return int(value)
    except ValueError:
        return 0


CredentialsT = TypeVar("CredentialsT", APNsCredentials, FCMCredentials)


class _ProviderClient(Generic[CredentialsT]):
    """A provider's credentials, the shared HTTP client and one cached token."""

    def __init__(
        self,
        credentials: CredentialsT,
        client: httpx.AsyncClient,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.credentials = credentials
        self.client = client
        self.clock = clock
        # The authorization token and when to stop using it.
        self._token: tuple[str, float] | None = None
        self._lock = asyncio.Lock()


class APNsClient(_ProviderClient[APNsCredentials]):
    """Send alerts and Live Activity updates with one cached provider token."""

    async def _authorization(self) -> str:
        async with self._lock:
            now = self.clock()
            if self._token is None or self._token[1] <= now:
                token = await asyncio.to_thread(
                    jwt.encode,
                    {"iss": self.credentials.team_id, "iat": int(now)},
                    self.credentials.private_key,
                    algorithm="ES256",
                    headers={"kid": self.credentials.key_id},
                )
                self._token = (token, now + APNS_TOKEN_LIFETIME)
            return self._token[0]

    async def send(self, notification: ApnsNotification) -> ProviderResult:
        """POST one notification."""
        provider_token = await self._authorization()
        headers = {
            "authorization": f"bearer {provider_token}",
            "apns-topic": notification.topic,
            "apns-push-type": notification.push_type,
            "apns-priority": str(notification.priority),
            "apns-expiration": str(notification.expiration),
            "content-type": "application/json",
        }
        if notification.collapse_id:
            headers["apns-collapse-id"] = notification.collapse_id
        host = APNS_HOSTS[notification.environment]
        response = await self.client.post(
            f"{host}/3/device/{notification.token}",
            headers=headers,
            content=notification.payload,
        )
        if response.status_code == 200:
            return ProviderResult("sent")
        reason = _json(response).get("reason")
        if response.status_code == 410 or reason in _APNS_UNREGISTERED:
            return ProviderResult("unregistered", "apns_unregistered")
        if reason == "ExpiredProviderToken":
            # Renew once, not once per concurrent rejection: Apple refuses
            # frequent renewals (TooManyProviderTokenUpdates).
            if self._token is not None and self._token[0] == provider_token:
                self._token = None
            return ProviderResult("retry", "apns_expired_provider_token")
        if response.status_code == 429 or response.status_code >= 500:
            return ProviderResult(
                "retry", f"apns_{response.status_code}", _retry_after(response)
            )
        return ProviderResult("failed", f"apns_{response.status_code}")


class FCMClient(_ProviderClient[FCMCredentials]):
    """Send data messages with a cached Google OAuth access token."""

    # The last OAuth failure, answered from memory until it expires.
    _failure: tuple[ProviderResult, float] | None = None

    async def _authorization(self) -> str | ProviderResult:
        async with self._lock:
            now = self.clock()
            if self._token is not None and self._token[1] > now:
                return self._token[0]
            if self._failure is not None and self._failure[1] > now:
                result, until = self._failure
                return ProviderResult(
                    result.status, result.code, max(1, int(until - now))
                )
            result = await self._request_token(now)
            if isinstance(result, ProviderResult):
                self._failure = (result, now + FCM_AUTH_BACKOFF)
                return ProviderResult(result.status, result.code, FCM_AUTH_BACKOFF)
            self._failure = None
            return result

    async def _request_token(self, now: float) -> str | ProviderResult:
        assertion = await asyncio.to_thread(
            jwt.encode,
            {
                "iss": self.credentials.client_email,
                "scope": FCM_SCOPE,
                "aud": GOOGLE_OAUTH_URL,
                "iat": int(now),
                "exp": int(now) + 3600,
            },
            self.credentials.private_key,
            algorithm="RS256",
        )
        response = await self.client.post(
            GOOGLE_OAUTH_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if response.status_code != 200:
            retry = response.status_code == 429 or response.status_code >= 500
            return ProviderResult("retry" if retry else "failed", "fcm_auth_failed")
        body = _json(response)
        token = body.get("access_token")
        expires_in = min(_seconds(body.get("expires_in", 3600)), 3600)
        if not isinstance(token, str) or not token or expires_in <= 60:
            return ProviderResult("retry", "fcm_invalid_auth_response")
        self._token = (token, now + expires_in - 60)
        return token

    async def send(
        self, *, token: str, app_id: str, data: dict[str, str], ttl: int
    ) -> ProviderResult:
        """Send a high-priority data message; the app renders the notification."""
        authorization = await self._authorization()
        if isinstance(authorization, ProviderResult):
            return authorization
        response = await self.client.post(
            "https://fcm.googleapis.com/v1/projects/"
            f"{self.credentials.project_id}/messages:send",
            headers={"authorization": f"Bearer {authorization}"},
            json={
                "message": {
                    "token": token,
                    "data": data,
                    "android": {
                        "priority": "high",
                        "ttl": f"{ttl}s",
                        "restricted_package_name": app_id,
                    },
                }
            },
        )
        if response.is_success:
            return ProviderResult("sent")
        if response.status_code == 401:
            # An expired or revoked OAuth token: the next attempt fetches a new one.
            self._token = None
            return ProviderResult("retry", "fcm_401")
        if response.status_code == 429 or response.status_code >= 500:
            return ProviderResult(
                "retry", f"fcm_{response.status_code}", _retry_after(response)
            )
        if response.status_code == 404 or self._token_rejected(response):
            return ProviderResult("unregistered", "fcm_unregistered")
        # SENDER_ID_MISMATCH and auth errors point at proxy configuration; never
        # make backends forget devices because of them.
        return ProviderResult("failed", f"fcm_{response.status_code}")

    @staticmethod
    def _token_rejected(response: httpx.Response) -> bool:
        error = _json(response).get("error")
        details = error.get("details") if _is_json_object(error) else None
        return _is_json_array(details) and any(
            _rejects_token(item) for item in details if _is_json_object(item)
        )


def _rejects_token(detail: dict[str, object]) -> bool:
    """Whether one FCM error detail says the device token is gone or invalid."""
    if detail.get("errorCode") == "UNREGISTERED":
        return True
    violations = detail.get("fieldViolations")
    return _is_json_array(violations) and any(
        _is_json_object(violation) and violation.get("field") == "message.token"
        for violation in violations
    )
