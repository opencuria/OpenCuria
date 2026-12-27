"""First visits of new preview hosts, before somebody waits for them."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import httpx
import pytest
from django.core.cache import cache
from redis.exceptions import RedisError

from apps.runners.domain.previews import parse_preview_settings
from apps.runners.services.infra import preview_hosts
from apps.runners.services.infra.preview_hosts import PreviewHosts

KEY = "abcdefghijklmnop"
DOMAIN = parse_preview_settings("https://oc.test", "preview.oc.test", "")
USERCONTENT = parse_preview_settings("https://oc.test", "previews.example.net", "")
PORTS = parse_preview_settings("https://oc.test", "", "8100-8101")
PLAIN = parse_preview_settings("http://oc.test", "preview.oc.test", "")
OFF = parse_preview_settings("https://oc.test", "", "")


@pytest.fixture(autouse=True)
def _fresh_allowance():
    cache.clear()
    yield
    cache.clear()


class Proxy:
    """The proxy in front: records visits and answers or fails them."""

    def __init__(self, failure: Exception | None = None) -> None:
        self.visits: list[tuple[str, str]] = []
        self.failure = failure
        self.release = asyncio.Event()
        self.release.set()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.visits.append((request.method, str(request.url)))
        await self.release.wait()
        if self.failure is not None:
            raise self.failure
        # A redirect elsewhere is an answer like any other.
        return httpx.Response(302, headers={"location": "https://elsewhere.test/"})


async def warm_up(config, proxy: Proxy, *keys: str) -> PreviewHosts:
    hosts = PreviewHosts(
        configuration=lambda: config, network=lambda: httpx.MockTransport(proxy)
    )
    for key in keys:
        hosts.warm_up(key)
    await asyncio.gather(*hosts._visits)
    return hosts


@pytest.mark.parametrize(
    ("config", "host"),
    [
        (DOMAIN, f"{KEY}.preview.oc.test"),
        (USERCONTENT, f"{KEY}.previews.example.net"),
    ],
)
async def test_new_hosts_with_a_certificate_of_their_own_are_visited_once(config, host):
    proxy = Proxy()
    hosts = await warm_up(config, proxy, KEY)
    assert proxy.visits == [("HEAD", f"https://{host}/robots.txt")]
    assert not hosts._visits


@pytest.mark.parametrize("config", [PORTS, PLAIN, OFF])
async def test_hosts_without_one_are_left_alone(config):
    proxy = Proxy()
    await warm_up(config, proxy, KEY)
    assert not proxy.visits


async def test_nobody_waits_for_a_visit():
    proxy = Proxy()
    proxy.release.clear()
    hosts = PreviewHosts(
        configuration=lambda: DOMAIN, network=lambda: httpx.MockTransport(proxy)
    )
    hosts.warm_up(KEY)
    (visit,) = hosts._visits
    assert not visit.done()
    proxy.release.set()
    await visit


async def test_visits_leave_certificates_for_people(monkeypatch):
    monkeypatch.setattr(preview_hosts, "WARM_UPS", 2)
    proxy = Proxy()
    await warm_up(DOMAIN, proxy, *(letter * 16 for letter in "abcd"))
    assert len(proxy.visits) == 2
    # Other server processes share the allowance through the cache.
    await warm_up(DOMAIN, proxy, KEY)
    assert len(proxy.visits) == 2


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), OSError("tls")])
async def test_failed_visits_stay_silent(failure):
    proxy = Proxy(failure)
    hosts = await warm_up(DOMAIN, proxy, KEY)
    assert len(proxy.visits) == 1
    assert not hosts._visits


async def test_a_lost_cache_skips_the_visit(monkeypatch):
    lost = Mock(**{"add.side_effect": RedisError("refused")})
    monkeypatch.setattr(preview_hosts, "cache", lost)
    proxy = Proxy()
    hosts = await warm_up(DOMAIN, proxy, KEY)
    assert not proxy.visits
    assert not hosts._visits


async def test_visits_end_in_time(monkeypatch):
    monkeypatch.setattr(preview_hosts, "VISIT_SECONDS", 0.01)
    proxy = Proxy()
    proxy.release.clear()
    hosts = await warm_up(DOMAIN, proxy, KEY)
    assert len(proxy.visits) == 1
    assert not hosts._visits
