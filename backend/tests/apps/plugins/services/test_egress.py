"""Public HTTPS requests: checked hosts, checked redirects, bounded bodies."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx
import pytest

from apps.plugins.services import egress
from apps.plugins.services.egress import EgressResponse, Outgoing, PublicFetchError
from common.public_egress import NonPublicAddressError


@dataclass
class Web:
    """Answers by URL and the requests made."""

    pages: dict[str, httpx.Response] = field(default_factory=dict)
    seen: list[httpx.Request] = field(default_factory=list)

    def __setitem__(self, url: str, response: httpx.Response) -> None:
        self.pages[url] = response


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Web:
    """Answer requests from a table by URL; hosts ending .internal are private."""
    table = Web()

    def resolve(host: str, port: int) -> tuple[str, ...]:
        if host.endswith(".internal"):
            raise NonPublicAddressError(host)
        return ("203.0.113.7",)

    def transport(
        host: str, addresses: tuple[str, ...], **_: object
    ) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            table.seen.append(request)
            return table.pages.get(str(request.url), httpx.Response(404))

        return httpx.MockTransport(handle)

    monkeypatch.setattr(egress, "resolve_public_addresses", resolve)
    monkeypatch.setattr(egress, "pinned_transport", transport)
    return table


def test_get_returns_status_body_and_lowercase_headers(web):
    web["https://a.test/x"] = httpx.Response(
        200, content=b"hello", headers={"Content-Type": "text/HTML; charset=utf-8"}
    )

    response = egress.get("https://a.test/x")

    assert (response.status, response.body, response.url) == (
        200,
        b"hello",
        "https://a.test/x",
    )
    assert response.content_type == "text/html"
    request = web.seen[0]
    assert request.headers["user-agent"] == egress.USER_AGENT


def test_redirects_are_followed_and_checked(web):
    web["https://a.test/old"] = httpx.Response(302, headers={"Location": "/new"})
    web["https://a.test/new"] = httpx.Response(200, content=b"moved")
    assert egress.get("https://a.test/old").body == b"moved"

    web["https://a.test/away"] = httpx.Response(
        301, headers={"Location": "https://db.internal/admin"}
    )
    with pytest.raises(PublicFetchError, match="not a public"):
        egress.get("https://a.test/away")

    web["https://a.test/plain"] = httpx.Response(
        301, headers={"Location": "http://a.test/x"}
    )
    with pytest.raises(PublicFetchError, match="Only public HTTPS"):
        egress.get("https://a.test/plain")


def test_see_other_turns_a_post_into_a_get_and_redirects_are_bounded(web):
    web["https://a.test/form"] = httpx.Response(303, headers={"Location": "/done"})
    web["https://a.test/done"] = httpx.Response(200, content=b"ok")
    response = egress.request(
        Outgoing("POST", "https://a.test/form", json_body={"a": 1})
    )
    assert response.body == b"ok"
    assert [r.method for r in web.seen] == ["POST", "GET"]

    web["https://a.test/loop"] = httpx.Response(302, headers={"Location": "/loop"})
    with pytest.raises(PublicFetchError, match="Too many redirects"):
        egress.get("https://a.test/loop")


def test_without_following_a_redirect_is_the_answer(web):
    web["https://a.test/r"] = httpx.Response(307, headers={"Location": "/s"})
    response = egress.request(
        Outgoing("GET", "https://a.test/r"), follow_redirects=False
    )
    assert response.status == 307
    web["https://a.test/bare"] = httpx.Response(302)
    assert egress.get("https://a.test/bare").status == 302


def test_large_bodies_and_transport_errors_fail_with_safe_messages(
    web, monkeypatch: pytest.MonkeyPatch
):
    web["https://a.test/big"] = httpx.Response(200, content=b"x" * 2048)
    with pytest.raises(PublicFetchError, match="too large"):
        egress.get("https://a.test/big", max_bytes=1024)

    def broken(*_: object, **__: object) -> EgressResponse:
        raise httpx.ConnectError("secret detail")

    monkeypatch.setattr(egress, "_send", broken)
    with pytest.raises(PublicFetchError, match=r"^The request failed$"):
        egress.get("https://a.test/x")


@pytest.mark.parametrize(
    "url",
    ["http://a.test/", "https://user@a.test/", "https://a.test:99999/", "ftp://x"],
)
def test_only_plain_https_urls_are_fetched(web, url):
    with pytest.raises(PublicFetchError):
        egress.get(url)
