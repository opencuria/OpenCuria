"""Configuration, handle sealing, VAPID parsing and rate limiting."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import time
from pathlib import Path

import jwt
import pytest

from push_proxy.__main__ import exception_type_only
from push_proxy.config import ConfigError, load_settings
from push_proxy.encoding import b64url_decode, b64url_encode
from push_proxy.handles import Destination, HandleSealer
from push_proxy.ratelimit import (
    ConcurrencyLimiter,
    RateLimiter,
    RecentKeys,
    client_address,
    client_key,
    network_key,
)
from push_proxy.vapid import VapidError, authenticate

from .conftest import PUBLIC_URL, Backend, write_handle_keys

DESTINATION = Destination(
    platform="ios",
    app_id="com.opencuria.mobile",
    environment="production",
    kind="alert",
    token="ab" * 32,
    server="thumbprint",
)


def test_settings_load_both_providers(settings):
    assert settings.public_url == PUBLIC_URL
    assert settings.app_ids("ios") == {
        "com.opencuria.mobile",
        "com.opencuria.mobile.dev",
    }
    assert settings.app_ids("android") == {"com.opencuria.mobile"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"PUSH_PROXY_PUBLIC_URL": ""}, "PUSH_PROXY_PUBLIC_URL"),
        ({"PUSH_PROXY_PUBLIC_URL": "http://push.example.com"}, "PUSH_PROXY_PUBLIC_URL"),
        (
            {"PUSH_PROXY_PUBLIC_URL": "https://push.example.com/v1"},
            "PUSH_PROXY_PUBLIC_URL",
        ),
        (
            {"PUSH_PROXY_PUBLIC_URL": "https://push.example.com:99999"},
            "PUSH_PROXY_PUBLIC_URL",
        ),
        ({"PUSH_PROXY_HANDLE_KEYS_FILE": ""}, "PUSH_PROXY_HANDLE_KEYS_FILE"),
        ({"PUSH_PROXY_HANDLE_KEYS_FILE": "/does/not/exist"}, "readable"),
        ({"FORWARDED_ALLOW_IPS": "proxy.local"}, "FORWARDED_ALLOW_IPS"),
        ({"APNS_KEY_ID": ""}, "must be set together"),
        ({"APNS_TEAM_ID": "private-sentinel"}, "10-character"),
        ({"APNS_APP_IDS": "bad id"}, "APNS_APP_IDS"),
        ({"APNS_PRIVATE_KEY_FILE": "relative.p8"}, "absolute"),
        ({"APNS_PRIVATE_KEY_FILE": "/does/not/exist"}, "readable"),
        ({"FCM_APP_IDS": ""}, "must be set together"),
    ],
)
def test_invalid_settings_fail_startup(env, change, message):
    with pytest.raises(ConfigError, match=message) as error:
        load_settings({**env, **change})
    assert "private-sentinel" not in str(error.value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("HTTPS://Push.Example.test/", PUBLIC_URL),
        ("https://push.example.test:443", PUBLIC_URL),
        ("https://push.example.test:8443", f"{PUBLIC_URL}:8443"),
        ("http://[::1]:80", "http://[::1]"),
    ],
)
def test_public_url_is_normalized_like_the_servers_audience(env, value, expected):
    settings = load_settings({**env, "PUSH_PROXY_PUBLIC_URL": value})
    assert settings.public_url == expected


def test_providers_are_optional_but_not_both(env):
    without_fcm = {k: v for k, v in env.items() if not k.startswith("FCM_")}
    assert load_settings(without_fcm).fcm is None
    without_apns = {k: v for k, v in env.items() if not k.startswith("APNS_")}
    assert load_settings(without_apns).apns is None
    neither = {k: v for k, v in without_fcm.items() if not k.startswith("APNS_")}
    with pytest.raises(ConfigError, match="Configure APNs"):
        load_settings(neither)


@pytest.mark.parametrize("provider", ["apns", "fcm"])
def test_wrong_key_types_fail_without_disclosing_secrets(env, provider_keys, provider):
    if provider == "apns":
        Path(env["APNS_PRIVATE_KEY_FILE"]).write_text(provider_keys["fcm"])
        name = "APNS_PRIVATE_KEY_FILE"
    else:
        account = Path(env["FCM_SERVICE_ACCOUNT_FILE"])
        data = json.loads(account.read_text())
        account.write_text(json.dumps({**data, "private_key": provider_keys["apns"]}))
        name = "FCM_SERVICE_ACCOUNT_FILE"
    with pytest.raises(ConfigError, match=name) as error:
        load_settings(env)
    assert "BEGIN PRIVATE KEY" not in str(error.value)


def test_handles_round_trip_deterministically_and_reject_tampering():
    sealer = HandleSealer([os.urandom(64)])
    handle = sealer.seal(DESTINATION)
    assert sealer.seal(DESTINATION) == handle
    assert sealer.open(handle) == DESTINATION
    raw = bytearray(b64url_decode(handle))
    raw[-1] ^= 1
    assert sealer.open(b64url_encode(bytes(raw))) is None
    raw = bytearray(b64url_decode(handle))
    raw[0] = 2
    assert sealer.open(b64url_encode(bytes(raw))) is None
    assert sealer.open("!!") is None
    assert HandleSealer([os.urandom(64)]).open(handle) is None


def test_base64url_is_strict():
    assert b64url_decode(b64url_encode(b"\xff\xfe")) == b"\xff\xfe"
    for value in ("a+b", "ab==", "a", "a b"):
        with pytest.raises(ValueError, match="Invalid base64url value"):
            b64url_decode(value)


def test_vapid_accepts_whitespace_variants_and_rejects_extra_params():
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60},
        backend.private_key,
        algorithm="ES256",
    )
    sender = authenticate(f"vapid  t={token} ,k={backend.server_key}", PUBLIC_URL)
    assert sender.thumbprint
    assert (
        authenticate(f"Vapid k={backend.server_key}, t={token}", PUBLIC_URL) == sender
    )
    for header in (
        f"vapid t={token}, k={backend.server_key}, x=1",
        f"vapid t={token}; k={backend.server_key}",
        f"vapid t={token}",
        None,
    ):
        with pytest.raises(VapidError):
            authenticate(header, PUBLIC_URL)


def test_vapid_requires_expiry_and_audience():
    backend = Backend()
    for claims in ({"aud": PUBLIC_URL}, {"exp": int(time.time()) + 60}):
        token = jwt.encode(claims, backend.private_key, algorithm="ES256")
        with pytest.raises(VapidError):
            authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


def test_vapid_accepts_an_optional_contact():
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60, "sub": "mailto:a@b.test"},
        backend.private_key,
        algorithm="ES256",
    )
    assert authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": [PUBLIC_URL, "https://other.example"]},
        {"aud": f"{PUBLIC_URL}/"},
        {"aud": f"{PUBLIC_URL}:443"},
        {"aud": PUBLIC_URL.upper()},
        {"exp": float(int(time.time()) + 60)},
        {"exp": True},
        {"exp": str(int(time.time()) + 60)},
        {"sub": 42},
    ],
)
def test_vapid_claims_must_match_exactly(claims):
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60, **claims},
        backend.private_key,
        algorithm="ES256",
    )
    with pytest.raises(VapidError):
        authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


def test_vapid_refuses_other_algorithms_and_keys():
    backend = Backend()
    claims = {"aud": PUBLIC_URL, "exp": int(time.time()) + 60}
    raw_key = b64url_decode(backend.server_key)
    for token in (
        jwt.encode(claims, "", algorithm="none"),
        # Algorithm confusion: the public key as an HMAC secret.
        jwt.encode(claims, raw_key, algorithm="HS256"),
    ):
        with pytest.raises(VapidError):
            authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)
    token = jwt.encode(claims, backend.private_key, algorithm="ES256")
    compressed = b64url_encode(bytes([2 + raw_key[-1] % 2]) + raw_key[1:33])
    for header in (
        f"vapid t={token}, k={compressed}",
        f"vapid t={token}, k={backend.server_key}=",
        f"vapid t={token}, t={token}, k={backend.server_key}",
        f"vapid t={token}, k={backend.server_key}" + " " * 2048,
    ):
        with pytest.raises(VapidError):
            authenticate(header, PUBLIC_URL)


def test_vapid_expiry_window_allows_a_minute_of_clock_skew():
    backend = Backend()
    now = time.time()

    def header(expires: int) -> str:
        token = jwt.encode(
            {"aud": PUBLIC_URL, "exp": expires}, backend.private_key, algorithm="ES256"
        )
        return f"vapid t={token}, k={backend.server_key}"

    assert authenticate(header(int(now) - 30), PUBLIC_URL, now)
    assert authenticate(header(int(now) + 24 * 3600 + 30), PUBLIC_URL, now)
    for expires in (int(now) - 120, int(now) + 24 * 3600 + 120):
        with pytest.raises(VapidError):
            authenticate(header(expires), PUBLIC_URL, now)


def test_rate_limiter_refills_and_bounds_memory():
    limiter = RateLimiter(rate=1, burst=2, max_keys=2)
    assert limiter.acquire("a", now=0) == 0
    assert limiter.acquire("a", now=0) == 0
    assert limiter.acquire("a", now=0) == 1
    assert limiter.acquire("a", now=1.5) == 0
    limiter.acquire("b", now=2)
    limiter.acquire("c", now=2)
    assert "a" not in limiter._buckets
    assert len(limiter._buckets) == 2


def test_handle_keys_accept_standard_and_urlsafe_base64(env, tmp_path):
    key = os.urandom(64)
    standard = base64.b64encode(key).decode()
    urlsafe = base64.urlsafe_b64encode(key).decode().rstrip("=")
    path = tmp_path / "keys"
    path.write_text(f"{standard}, {urlsafe}\n")
    settings = load_settings({**env, "PUSH_PROXY_HANDLE_KEYS_FILE": str(path)})
    assert settings.handle_keys == (key, key)


@pytest.mark.parametrize("content", ["", "\n", "c2hvcnQ=", "private-sentinel"])
def test_invalid_handle_key_files_fail_without_disclosing_them(env, tmp_path, content):
    path = tmp_path / "keys"
    path.write_text(content)
    with pytest.raises(ConfigError, match="PUSH_PROXY_HANDLE_KEYS_FILE") as error:
        load_settings({**env, "PUSH_PROXY_HANDLE_KEYS_FILE": str(path)})
    assert "private-sentinel" not in str(error.value)


def test_handle_key_files_list_keys_per_line(env, tmp_path):
    first, second = os.urandom(64), os.urandom(64)
    path = write_handle_keys(tmp_path / "keys", first, second)
    settings = load_settings({**env, "PUSH_PROXY_HANDLE_KEYS_FILE": path})
    assert settings.handle_keys == (first, second)


def test_trusted_proxies(env):
    assert load_settings(env).trusted_proxies == (ipaddress.ip_network("127.0.0.1/32"),)
    everyone = load_settings({**env, "FORWARDED_ALLOW_IPS": "*"}).trusted_proxies
    assert ipaddress.ip_address("203.0.113.9") in everyone[0]
    assert ipaddress.ip_address("2001:db8::1") in everyone[1]
    listed = load_settings({**env, "FORWARDED_ALLOW_IPS": "10.0.0.0/8, ::1"})
    assert len(listed.trusted_proxies) == 2


ANY = (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))
LOCAL = (ipaddress.ip_network("127.0.0.1/32"),)


@pytest.mark.parametrize(
    ("peer", "forwarded", "trusted", "expected"),
    [
        # The reverse proxy appended the address it saw; the rest is spoofable.
        ("172.18.0.2", ["198.51.100.1, 203.0.113.9"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["198.51.100.1", "203.0.113.9"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["2001:db8::7"], ANY, "2001:db8::7"),
        ("172.18.0.2", [], ANY, "172.18.0.2"),
        ("172.18.0.2", ["not-an-ip"], ANY, "172.18.0.2"),
        ("172.18.0.2", ["203.0.113.9:4711"], ANY, "203.0.113.9"),
        ("172.18.0.2", ["[2001:db8::7]:4711"], ANY, "2001:db8::7"),
        # Untrusted peers cannot choose their address.
        ("203.0.113.9", ["198.51.100.1"], LOCAL, "203.0.113.9"),
        ("127.0.0.1", ["198.51.100.1"], LOCAL, "198.51.100.1"),
    ],
)
def test_client_address_trusts_only_the_last_proxy_hop(
    peer, forwarded, trusted, expected
):
    assert client_address(peer, forwarded, trusted) == expected


def test_client_keys_group_ipv6_subscribers():
    assert client_key("203.0.113.9") == "203.0.113.9"
    assert client_key("2001:db8:1:2:aaaa::1") == client_key("2001:db8:1:2:bbbb::2")
    assert client_key("2001:db8:1:2::1") != client_key("2001:db8:1:3::1")
    assert client_key("::ffff:203.0.113.9") == "203.0.113.9"


def test_network_keys_group_ipv4_24_and_ipv6_48():
    assert network_key("203.0.113.9") == network_key("203.0.113.200")
    assert network_key("203.0.113.9") != network_key("203.0.114.9")
    assert network_key("2001:db8:1:2::1") == network_key("2001:db8:1:ffff::1")
    assert network_key("2001:db8:1::1") != network_key("2001:db8:2::1")
    assert network_key("::ffff:203.0.113.9") == "203.0.113.0/24"
    assert network_key("testclient") == "testclient"


def test_concurrency_limiter_caps_requests_in_flight_per_key():
    limiter = ConcurrencyLimiter(limit=2)
    assert limiter.acquire("a")
    assert limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    limiter.release("a")
    assert limiter.acquire("a")
    for key in ("a", "a", "b"):
        limiter.release(key)
    assert limiter._active == {}


def test_recent_keys_expire_and_stay_bounded():
    recent = RecentKeys(ttl=10, max_keys=2)
    recent.add("a", now=0)
    assert recent.contains("a", now=9)
    assert not recent.contains("a", now=10)
    assert "a" not in recent._added
    recent.add("b", now=0)
    recent.add("c", now=0)
    recent.add("d", now=0)
    assert list(recent._added) == ["c", "d"]
    recent.discard("c")
    assert not recent.contains("c", now=1)


def test_logged_exceptions_keep_only_their_type():
    secret = "ab" * 32
    try:
        raise RuntimeError(secret)
    except RuntimeError as error:
        current = exception_type_only(None, "error", {"exc_info": True})
        given = exception_type_only(None, "error", {"exc_info": error})
    assert current == given == {"error": "RuntimeError"}
    assert exception_type_only(None, "info", {"event": "x"}) == {"event": "x"}
