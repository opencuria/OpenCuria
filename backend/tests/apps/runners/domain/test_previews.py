"""Preview configuration: modes, hosts, URLs and keys."""

from __future__ import annotations

import pytest

from apps.runners.domain.previews import (
    PreviewMode,
    PreviewRef,
    is_preview_key,
    new_preview_key,
    parse_label,
    parse_ports,
    parse_preview_settings,
    preview_label,
    preview_settings,
    preview_url,
)

KEY = "abcdefghijk23456"


def test_nothing_set_turns_previews_off():
    config = parse_preview_settings("https://opencuria.example.com", "", "")
    assert not config.enabled
    assert config.match(f"{KEY}.opencuria.example.com") is None
    assert preview_url(config, KEY, None) is None


@pytest.mark.parametrize(
    ("public_url", "domain", "mode"),
    [
        # One domain: previews below the web app's own host.
        ("https://opencuria.example.com", "opencuria.example.com", PreviewMode.DOMAIN),
        (
            "https://opencuria.example.com",
            "preview.opencuria.example.com",
            PreviewMode.DOMAIN,
        ),
        ("http://oc.test:5173", "oc.test:8000", PreviewMode.DOMAIN),
        # A single label or an IP address has no subdomains on its site.
        ("https://localhost:5173", "localhost:8000", PreviewMode.USERCONTENT),
        ("https://10.0.0.5", "previews.10.0.0.5", PreviewMode.USERCONTENT),
        # Anything else is a usercontent site of its own.
        (
            "https://opencuria.example.com",
            "example-usercontent.com",
            PreviewMode.USERCONTENT,
        ),
    ],
)
def test_domains_on_the_web_apps_host_are_the_same_site(public_url, domain, mode):
    config = parse_preview_settings(public_url, domain, "")
    assert config.mode is mode
    assert config.same_site is (mode is PreviewMode.DOMAIN)
    assert config.match(f"{KEY}.{domain}".upper()) == PreviewRef(key=KEY)
    assert preview_url(config, KEY, None) == f"{config.scheme}://{KEY}.{domain}/"
    # The web app's own host and names that are no key are no previews.
    assert config.match(domain) is None
    assert config.match(f"www.{domain}") is None
    assert config.match(f"{KEY}.other.test") is None


def test_certificate_names_match_preview_hosts_without_ports():
    """Proxies ask for host names (TLS SNI) without the port a domain may carry."""
    dev = parse_preview_settings("http://oc.test:5173", "oc.test:8000", "")
    assert dev.match_name(f"{KEY}.oc.test") == PreviewRef(key=KEY)
    usercontent = parse_preview_settings("https://oc.test", "usercontent.test", "")
    assert usercontent.match_name(f"{KEY.upper()}.usercontent.test.") == PreviewRef(
        key=KEY
    )
    assert usercontent.match_name("usercontent.test") is None
    assert usercontent.match_name(f"x.{KEY}.usercontent.test") is None
    ports = parse_preview_settings("https://oc.test", "", "8100-8101")
    assert ports.match_name(f"{KEY}.oc.test") is None
    off = parse_preview_settings("https://oc.test", "", "")
    assert off.match_name(f"{KEY}.oc.test") is None


def test_port_mode_previews_live_on_ports_of_the_web_apps_host():
    config = parse_preview_settings("http://192.168.1.20", "", "8100-8102")
    assert config.mode is PreviewMode.PORTS
    assert config.same_site
    assert not config.secure
    assert config.match("192.168.1.20:8101") == PreviewRef(port=8101)
    assert config.match("192.168.1.20:8103") is None
    assert config.match("192.168.1.20") is None
    assert config.match("10.0.0.1:8101") is None
    assert preview_url(config, KEY, 8101) == "http://192.168.1.20:8101/"
    assert preview_url(config, KEY, None) is None
    # Under another name a preview port serves nothing, least of all the admin.
    for host in ("192.168.1.20:8101", "localhost:8100", "[::1]:8102", " a.test:8100 "):
        assert config.claims(host)
    for host in ("192.168.1.20", "192.168.1.20:8103", "8100", "", "a.test:", "a:x8100"):
        assert not config.claims(host)
    ipv6 = parse_preview_settings("http://[fd00::1]", "", "8100")
    assert ipv6.match("[fd00::1]:8100") == PreviewRef(port=8100)
    assert preview_url(ipv6, KEY, 8100) == "http://[fd00::1]:8100/"


@pytest.mark.parametrize(
    ("public_url", "domain", "ports", "error"),
    [
        ("https://a.test", "p.test", "8100-8199", "not both"),
        ("https://a.test", "", "8199-8100", "not a valid port range"),
        ("https://a.test", "", "80-90-100", "must look like"),
        ("https://a.test", "", "0-10", "not a valid port range"),
        ("https://a.test", "bad_domain!", "", "host name"),
        # A usercontent site's cookies reach iframes only with Secure.
        ("http://a.test", "usercontent.test", "", "https"),
        ("http://localhost:5173", "localhost:8000", "", "https"),
    ],
)
def test_malformed_settings_are_refused(public_url, domain, ports, error):
    with pytest.raises(ValueError, match=error):
        parse_preview_settings(public_url, domain, ports)


def test_ports_parse_ranges_and_single_ports():
    assert parse_ports("8100-8102") == range(8100, 8103)
    assert parse_ports(" 9000 ") == range(9000, 9001)


def test_keys_are_random_and_never_names():
    keys = {new_preview_key() for _ in range(50)}
    assert len(keys) == 50
    assert all(is_preview_key(key) for key in keys)
    assert not is_preview_key("my-workspace-web")


def test_the_running_configuration_comes_from_settings(settings):
    settings.PUBLIC_URL = "https://opencuria.example.com"
    settings.PREVIEW_DOMAIN = "preview.opencuria.example.com"
    settings.PREVIEW_PORTS = ""
    assert preview_settings().mode is PreviewMode.DOMAIN


def test_port_views_are_hosts_of_their_own_in_domain_modes():
    config = parse_preview_settings(
        "https://opencuria.example.com", "preview.opencuria.example.com", ""
    )
    assert config.port_views
    host = f"{KEY}-8000.preview.opencuria.example.com"
    assert config.host(KEY, None, 8000) == host
    assert config.origin(KEY, None, 8000) == f"https://{host}"
    assert config.match(host.upper()) == PreviewRef(key=KEY, view=8000)
    assert config.claims(host)
    assert not config.claims("opencuria.example.com:8100")
    assert config.match_name(host) == PreviewRef(key=KEY, view=8000)
    # Port mode has no hosts to spare for port views.
    ports = parse_preview_settings("http://10.0.0.5", "", "8100-8101")
    assert not ports.port_views
    assert ports.host(KEY, 8100, 8000) is None


@pytest.mark.parametrize(
    ("label", "ref"),
    [
        (KEY, PreviewRef(key=KEY)),
        (f"{KEY}-8000", PreviewRef(key=KEY, view=8000)),
        (f"{KEY}-65535", PreviewRef(key=KEY, view=65535)),
        (f"{KEY}-65536", None),
        (f"{KEY}-0", None),
        (f"{KEY}-08000", None),
        (f"{KEY}-", None),
        ("my-workspace-8000", None),
    ],
)
def test_labels_name_a_preview_or_one_of_its_port_views(label, ref):
    assert parse_label(label) == ref
    if ref is not None:
        assert preview_label(ref.key or "", ref.view) == label
