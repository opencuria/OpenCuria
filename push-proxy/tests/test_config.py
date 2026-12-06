"""Configuration: providers, public URL, handle key files and trusted proxies."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
from pathlib import Path

import pytest

from push_proxy.config import ConfigError, load_settings

from .conftest import PUBLIC_URL, write_handle_keys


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
