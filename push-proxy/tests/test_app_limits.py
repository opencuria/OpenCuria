"""The push proxy's limits per address, network, sender and handle, on a fake clock.

Each token bucket gives its burst at once and then refills at its rate: right
before a whole token is back a request is refused (Retry-After 1), right after
it is admitted.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Literal

import httpx
import pytest

from push_proxy import ratelimit
from push_proxy.app import ApiError, PushProxy, create_app
from push_proxy.config import Settings

from .app_fixtures import handle_for, push
from .conftest import AppClient, Backend, Network, ciphertext


class FakeTime:
    """Stands in for the ``time`` module of ``push_proxy.ratelimit``."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(ratelimit, "time", fake)
    return fake


@pytest.fixture
def proxy(settings: Settings) -> PushProxy:
    return PushProxy(settings, apns=None, fcm=None)


def take(
    proxy: PushProxy, endpoint: Literal["registration", "push"], client: str
) -> int | None:
    """Admit one request; return 0 or the Retry-After of the refusal."""
    try:
        with proxy.admit(endpoint, client):
            return 0
    except ApiError as error:
        refusal = error
    assert (refusal.code, str(refusal)) == ("rate_limited", "rate_limited")
    return refusal.retry_after


def just_before_a_token(rate: float) -> float:
    """Seconds after which an empty bucket of *rate* holds just under one token.

    A bucket refilling one token more per second would hold more than one.
    """
    return 1 / (rate + 0.5)


def just_after_a_token(rate: float) -> float:
    """Seconds after which an empty bucket of *rate* holds just over one token."""
    return 1 / (rate - 0.5)


@pytest.mark.parametrize(
    ("endpoint", "burst", "rate"), [("registration", 60, 2), ("push", 1000, 100)]
)
def test_an_address_gets_its_burst_at_once_then_its_rate(
    proxy, clock, endpoint, burst, rate
):
    address = "198.51.100.7"
    assert [take(proxy, endpoint, address) for _ in range(burst)] == [0] * burst
    assert take(proxy, endpoint, address) == 1
    assert take(proxy, endpoint, "198.51.100.8") == 0
    emptied = clock.now
    clock.now = emptied + just_before_a_token(rate)
    assert take(proxy, endpoint, address) == 1
    clock.now = emptied + just_after_a_token(rate)
    assert take(proxy, endpoint, address) == 0
    assert take(proxy, endpoint, address) == 1


@pytest.mark.parametrize(
    ("endpoint", "per_address", "burst", "rate"),
    [("registration", 60, 600, 20), ("push", 1000, 10_000, 1000)],
)
def test_a_network_gets_ten_addresses_worth(
    proxy, clock, endpoint, per_address, burst, rate
):
    for host in range(1, burst // per_address + 1):
        address = f"198.51.100.{host}"
        assert all(take(proxy, endpoint, address) == 0 for _ in range(per_address))
    assert take(proxy, endpoint, "198.51.100.200") == 1
    assert take(proxy, endpoint, "198.51.101.1") == 0
    emptied = clock.now
    clock.now = emptied + just_before_a_token(rate)
    assert take(proxy, endpoint, "198.51.100.201") == 1
    clock.now = emptied + just_after_a_token(rate)
    assert take(proxy, endpoint, "198.51.100.202") == 0


def test_registrations_and_pushes_have_separate_budgets(proxy, clock):
    address = "198.51.100.7"
    assert all(take(proxy, "registration", address) == 0 for _ in range(60))
    assert take(proxy, "registration", address) == 1
    assert take(proxy, "push", address) == 0


def test_an_address_holds_32_requests_and_a_network_256(proxy):
    with contextlib.ExitStack() as held:
        for host in range(1, 9):
            for _ in range(32):
                held.enter_context(proxy.admit("push", f"198.51.100.{host}"))
            assert take(proxy, "push", f"198.51.100.{host}") == 1
        assert take(proxy, "registration", "198.51.100.9") == 1
        assert take(proxy, "push", "198.51.101.1") == 0
    assert take(proxy, "push", "198.51.100.1") == 0


def test_a_refused_request_frees_the_slot_it_took(proxy):
    with contextlib.ExitStack() as held:
        for host in range(1, 9):
            for _ in range(32):
                held.enter_context(proxy.admit("push", f"198.51.100.{host}"))
        # .9 gets its address slot, then the network refuses: the slot is freed.
        for _ in range(40):
            assert take(proxy, "push", "198.51.100.9") == 1
    with contextlib.ExitStack() as held:
        for _ in range(32):
            held.enter_context(proxy.admit("push", "198.51.100.9"))


async def _push_errors(
    proxy: PushProxy, body: bytes, authorization: str, count: int
) -> list[ApiError]:
    errors: list[ApiError] = []
    for _ in range(count):
        with pytest.raises(ApiError) as raised:
            await proxy.push(body, authorization)
        errors.append(raised.value)
    return errors


def test_a_sender_gets_500_pushes_at_once_then_50_a_second(proxy, clock, backend):
    # Forged handles fail after authentication, so they spend the sender's budget.
    message = {"handle": "forged", "type": "alert", "payload": ciphertext()}
    body = json.dumps(message).encode()

    def codes(authorization: str, count: int = 1) -> list[tuple[str, int | None]]:
        errors = asyncio.run(_push_errors(proxy, body, authorization, count))
        return [(error.code, error.retry_after) for error in errors]

    authorization = backend.authorization()
    assert codes(authorization, 500) == [("invalid_handle", None)] * 500
    assert codes(authorization) == [("rate_limited", 1)]
    assert codes(Backend().authorization()) == [("invalid_handle", None)]
    emptied = clock.now
    clock.now = emptied + just_before_a_token(50)
    assert codes(authorization) == [("rate_limited", 1)]
    clock.now = emptied + just_after_a_token(50)
    assert codes(authorization) == [("invalid_handle", None)]


def test_a_handle_gets_30_pushes_at_once_then_one_a_second(settings, clock, backend):
    network = Network()
    app = create_app(settings, transport=httpx.MockTransport(network.handle))
    with AppClient(app) as client:
        handle = handle_for(client, backend)
        assert [push(client, backend, handle).status_code for _ in range(30)] == [
            200
        ] * 30
        refused = push(client, backend, handle)
        assert (refused.status_code, refused.headers["retry-after"]) == (429, "1")
        assert refused.json() == {"error": "rate_limited"}
        other = handle_for(client, backend, token="cd" * 32)
        assert push(client, backend, other).status_code == 200
        emptied = clock.now
        clock.now = emptied + just_before_a_token(1)
        assert push(client, backend, handle).status_code == 429
        clock.now = emptied + just_after_a_token(1)
        assert push(client, backend, handle).status_code == 200
    assert len(network.deliveries) == 32
