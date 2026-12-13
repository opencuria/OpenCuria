"""Tests for the contract between the app's interceptor and the gateway."""

from __future__ import annotations

import uuid

import pytest

from apps.mobile_apps.gateway_protocol import (
    BackendAddress,
    backend_path,
    gateway_path,
    is_label,
    parse_address,
)


@pytest.mark.parametrize(
    ("label", "port", "expected"),
    [
        ("api", "8000", BackendAddress("api", 8000)),
        ("API", "443", BackendAddress("api", 443)),
        ("a", "1", BackendAddress("a", 1)),
        ("my-app-2", "65535", BackendAddress("my-app-2", 65535)),
    ],
)
def test_valid_labels_and_ports_parse(
    label: str, port: str, expected: BackendAddress
) -> None:
    """Labels are lower-cased; ports are 1..65535."""
    assert parse_address(label, port) == expected


@pytest.mark.parametrize(
    ("label", "port"),
    [
        ("-api", "80"),
        ("api-", "80"),
        ("a.b", "80"),
        ("api_1", "80"),
        ("a" * 64, "80"),
        ("", "80"),
        ("api", "0"),
        ("api", "65536"),
        ("api", "-1"),
        ("api", "80a"),
        ("api", ""),
    ],
)
def test_invalid_labels_and_ports_are_refused(label: str, port: str) -> None:
    """One DNS label and a numeric port, or ValueError."""
    with pytest.raises(ValueError, match="Invalid backend"):
        parse_address(label, port)


def test_default_ports_select_the_process_port() -> None:
    """80 and 443 mean 'the port the process listens on'."""
    assert BackendAddress("api", 80).explicit_port is None
    assert BackendAddress("api", 443).host == "api.opencuria.local"
    assert BackendAddress("api", 8080).explicit_port == 8080
    assert BackendAddress("api", 8080).host == "api.opencuria.local:8080"


def test_labels_are_single_lowercase_dns_labels() -> None:
    """Upper case is no label until lowered."""
    assert is_label("a" * 63)
    assert not is_label("Api")
    assert not is_label("a" * 64)


def test_gateway_paths_name_the_app_label_and_port() -> None:
    """Clients append the path after the backend prefix."""
    app_id = uuid.UUID("12345678-1234-5678-1234-567812345678")

    assert gateway_path(app_id) == f"/ws/app-backends/{app_id}"
    assert backend_path(app_id, BackendAddress("api", 443)) == (
        f"/ws/app-backends/{app_id}/api/443"
    )
