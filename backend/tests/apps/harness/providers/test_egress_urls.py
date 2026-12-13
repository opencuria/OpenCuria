"""Provider base URLs: what is accepted, how it is resolved and what errors say."""

from __future__ import annotations

import socket

import pytest

from apps.harness.providers import egress
from apps.harness.providers.egress import (
    ProviderEndpoint,
    ProviderEndpointError,
    aresolve_endpoint,
    normalize_hosts,
    resolve_endpoint,
    validate_provider_base_url,
)
from common import public_egress

REQUIRED = r"^base_url is required$"
CONTROL = r"^base_url must not contain spaces or control characters$"
PORT = r"^base_url has an invalid port$"
SHAPE = r"^base_url must be an http\(s\) URL with a host$"
PARTS = r"^base_url must not contain user info, a query or a fragment$"
PRIVATE = r"^base_url must not target a private or local address$"


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, object]]:
    """Answer every lookup with a public address; record host and port."""
    lookups: list[tuple[str, object]] = []

    def getaddrinfo(host: str, port: object, *_args: object, **_kwargs: object):
        lookups.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(public_egress.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(egress.socket, "getaddrinfo", getaddrinfo)
    return lookups


def test_endpoint_errors_are_never_retried_and_name_their_provider() -> None:
    plain = ProviderEndpointError("bad url")
    named = ProviderEndpointError("bad url", provider="openrouter")

    assert (plain.provider, plain.is_retryable) == ("", False)
    assert (named.provider, named.is_retryable) == ("openrouter", False)
    assert str(named) == "bad url"


def test_private_host_allowlists_are_normalized() -> None:
    assert normalize_hosts(["  Models.LAN ", "[FD00::1]", "", "  "]) == frozenset(
        {"models.lan", "fd00::1"}
    )


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", REQUIRED),
        ("   ", REQUIRED),
        ("https://api.example/v 1", CONTROL),
        ("https://api.example/v1\x7f", CONTROL),
        ("https://api.example/\x00", CONTROL),
        ("https://api.example:notaport/v1", PORT),
        ("https://api.example:0/v1", SHAPE),
        ("ftp://api.example/v1", SHAPE),
        ("https:///v1", SHAPE),
        ("https://user@api.example/v1", PARTS),
        ("https://api.example/v1?key=1", PARTS),
        ("https://api.example/v1#top", PARTS),
        ("http://10.0.0.7:8000/v1", PRIVATE),
        ("http://[fd00::a]/v1", PRIVATE),
    ],
)
def test_unacceptable_base_urls_say_why(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_provider_base_url(url)


@pytest.mark.parametrize(
    ("url", "cleaned"),
    [
        ("  https://api.example/v1/  ", "https://api.example/v1"),
        ("https://api.example/v1!", "https://api.example/v1!"),
        ("https://api.example:1/v1", "https://api.example:1/v1"),
        ("https://api.example:65535/v1", "https://api.example:65535/v1"),
        ("https://api.example/v1/X/", "https://api.example/v1/X"),
    ],
)
def test_acceptable_base_urls_lose_only_surrounding_space_and_slashes(
    url: str, cleaned: str
) -> None:
    assert validate_provider_base_url(url) == cleaned


def test_allowlisted_private_literals_are_accepted_in_any_case() -> None:
    assert (
        validate_provider_base_url("http://[FD00::A]/v1", private_hosts=["fd00::a"])
        == "http://[FD00::A]/v1"
    )


@pytest.mark.parametrize(
    ("url", "port"),
    [
        ("https://api.example/v1", 443),
        ("HTTPS://api.example/v1", 443),
        ("http://api.example/v1", 80),
        ("http://api.example:8443/v1", 8443),
    ],
)
def test_endpoints_resolve_their_host_on_the_url_s_port(
    resolver: list[tuple[str, object]], url: str, port: int
) -> None:
    endpoint = resolve_endpoint(url, provider="openrouter")

    assert endpoint == ProviderEndpoint("api.example", ("93.184.216.34",))
    assert resolver == [("api.example", port)]


def test_allowlisted_private_hosts_resolve_on_the_url_s_port(
    resolver: list[tuple[str, object]],
) -> None:
    resolve_endpoint(
        "http://models.lan/v1", provider="openai", private_hosts=["models.lan"]
    )

    assert resolver == [("models.lan", 80)]


def test_allowlisted_private_literals_resolve_through_the_system_resolver() -> None:
    endpoint = resolve_endpoint(
        "http://10.1.2.3:8000/v1", provider="openai", private_hosts=["10.1.2.3"]
    )

    assert endpoint == ProviderEndpoint("10.1.2.3", ("10.1.2.3",))


def test_invalid_urls_fail_with_the_validation_message_and_provider() -> None:
    with pytest.raises(ProviderEndpointError, match=REQUIRED) as raised:
        resolve_endpoint("", provider="openrouter")

    assert raised.value.provider == "openrouter"


@pytest.mark.parametrize("answers", [[], None])
def test_unresolvable_private_hosts_fail_with_their_name_and_provider(
    monkeypatch: pytest.MonkeyPatch, answers: list[str] | None
) -> None:
    def getaddrinfo(*_args: object, **_kwargs: object) -> list[object]:
        if answers is None:
            raise OSError("no such host")
        return []

    monkeypatch.setattr(egress.socket, "getaddrinfo", getaddrinfo)

    with pytest.raises(
        ProviderEndpointError,
        match=(
            r"^Provider endpoint is not reachable: "
            r"Host 'models\.lan' could not be resolved$"
        ),
    ) as raised:
        resolve_endpoint(
            "http://models.lan/v1", provider="openai", private_hosts=["models.lan"]
        )

    assert raised.value.provider == "openai"


async def test_async_resolution_keeps_the_provider_of_its_errors() -> None:
    with pytest.raises(ProviderEndpointError) as raised:
        await aresolve_endpoint("http://127.0.0.1/v1", provider="openrouter")

    assert raised.value.provider == "openrouter"
