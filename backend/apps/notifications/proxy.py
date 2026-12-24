"""The only way out for mobile pushes: the push proxy's ``POST /v1/push``.

PUSH_PROXY_URL is operator configuration like DATABASE_URL, not a URL members
choose, so the private-address egress guard (``common.public_egress``) does not
apply: a proxy next to the control plane may resolve to a private or loopback
address (split DNS, ``http://127.0.0.1`` in development). Requests still never
follow redirects, end within ``REQUEST_SECONDS`` (below the outbox lease, so a
slow proxy cannot cause a second concurrent attempt) and read at most
``MAX_RESPONSE_BYTES`` of an answer.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal, Protocol

import httpx

from common.json_values import JsonObject, parse_json_object

from .configuration import PushSettings, get_push_settings

#: Wall-clock budget of one request: connect, upload and the whole answer.
REQUEST_SECONDS = 30.0
#: The proxy answers with small JSON objects; anything beyond is ignored.
MAX_RESPONSE_BYTES = 4096
#: A token is replaced this long before it expires.
TOKEN_RENEWAL_SECONDS = 60 * 60
_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
#: Reuse the connection between pushes; shorter than reverse proxies keep it.
_LIMITS = httpx.Limits(keepalive_expiry=60.0)
_CODE = re.compile(r"[^a-z0-9_:]")
# 502 also comes from a reverse proxy while the push proxy restarts; only the
# proxy's own provider_rejected answer is final. With 408 the proxy did not get
# the whole request in time and sent nothing.
_RETRYABLE = frozenset({408, 429, 500, 502, 503, 504})
_MAX_RETRY_AFTER = 15 * 60

MessageType = Literal["alert", "activity_start", "activity_update", "activity_end"]


@dataclass(frozen=True)
class DeliveryResult:
    """An attempt's outcome; ``code`` is bounded and never echoes a body."""

    status: Literal["sent", "retry", "invalid", "failed"]
    code: str = ""
    #: Seconds to wait before the next attempt (the proxy's Retry-After).
    retry_after: int = 0
    #: The proxy or the provider did not answer: the message may have arrived.
    in_doubt: bool = False


@dataclass(frozen=True)
class ProxyMessage:
    """One ciphertext for one proxy handle (push proxy protocol v1)."""

    handle: str
    type: MessageType
    payload: str
    #: How long the provider holds the message for a phone that is offline.
    ttl: int
    collapse_id: str | None = None
    timestamp: int | None = None
    stale_date: int | None = None
    dismissal_date: int | None = None
    #: A Live Activity update the user waits for: the proxy sends it at once.
    urgent: bool = False


def request_body(message: ProxyMessage) -> dict[str, str | int | bool]:
    """Return the JSON body of ``POST /v1/push`` (``PushIn`` of contracts/push).

    Unset fields stay off the wire, so that only what is used must match.
    """
    return {
        key: value
        for key, value in asdict(message).items()
        if value is not None and value is not False
    }


def _error_code(status: int, details: dict[str, Any]) -> str:
    error = str(details.get("error", ""))
    provider = str(details.get("provider_code", ""))
    code = "_".join(filter(None, [f"proxy_{status}", error]))
    if provider:
        code += f":{provider}"
    return _CODE.sub("", code.lower())[:64]


def _retry_after(value: str) -> int:
    """Delay-seconds only (the proxy never sends HTTP dates), bounded."""
    value = value.strip()
    return min(int(value), _MAX_RETRY_AFTER) if value.isdigit() else 0


def _details(body: bytes) -> JsonObject:
    try:
        details = parse_json_object(body)
    except ValueError:
        return {}
    return details or {}


def classify(status: int, body: bytes, retry_after: str = "") -> DeliveryResult:
    """Map a proxy answer to an outbox outcome."""
    if status == 200:
        return DeliveryResult("sent")
    details = _details(body)
    code = _error_code(status, details)
    if status == 410:
        return DeliveryResult("invalid", code)
    if status in _RETRYABLE and details.get("error") != "provider_rejected":
        return DeliveryResult(
            "retry",
            code,
            _retry_after(retry_after),
            in_doubt=status == 504
            or details.get("provider_code") == "provider_no_answer",
        )
    return DeliveryResult("failed", code)


class PushSender(Protocol):
    """Hands messages to the push proxy (``PushProxyClient``)."""

    async def send(self, message: ProxyMessage) -> DeliveryResult:
        """Deliver once; the outbox decides about retries."""
        ...

    async def close(self) -> None:
        """Release connections at worker shutdown."""
        ...


class PushProxyClient:
    """Sign requests with this server's VAPID key over one pooled connection."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        settings: PushSettings | None = None,
    ) -> None:
        self.settings = settings or get_push_settings()
        self.client = client or httpx.AsyncClient(
            http2=True,
            timeout=_TIMEOUT,
            limits=_LIMITS,
            follow_redirects=False,
        )
        self._authorization: tuple[str, int] | None = None

    async def close(self) -> None:
        """Release connections at worker shutdown."""
        await self.client.aclose()

    def _header(self) -> str:
        now = int(time.time())
        if (
            self._authorization is None
            or self._authorization[1] - TOKEN_RENEWAL_SECONDS <= now
        ):
            self._authorization = self.settings.identity.authorization(
                self.settings.audience, now
            )
        return self._authorization[0]

    async def send(self, message: ProxyMessage) -> DeliveryResult:
        """Deliver once; the outbox decides about retries."""
        if not self.settings.enabled:
            return DeliveryResult("failed", "proxy_disabled")
        try:
            async with asyncio.timeout(REQUEST_SECONDS):
                return await self._post(request_body(message))
        except TimeoutError:
            return DeliveryResult("retry", "proxy_timeout", in_doubt=True)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return DeliveryResult("retry", "proxy_unreachable")
        except httpx.RequestError:
            return DeliveryResult("retry", "proxy_no_answer", in_doubt=True)

    async def _post(self, body: dict[str, str | int | bool]) -> DeliveryResult:
        async with self.client.stream(
            "POST",
            f"{self.settings.proxy_url}/v1/push",
            json=body,
            headers={"authorization": self._header()},
        ) as response:
            answer = bytearray()
            async for chunk in response.aiter_bytes():
                answer.extend(chunk)
                if len(answer) > MAX_RESPONSE_BYTES:
                    # Not the proxy's JSON; the status alone decides.
                    answer.clear()
                    break
            return classify(
                response.status_code,
                bytes(answer),
                response.headers.get("retry-after", ""),
            )
