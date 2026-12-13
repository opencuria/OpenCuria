"""Tests for the Windows license administration rules.

The REST contract of the same service is in ``tests/apps/licensing/test_api.py``;
these cases cover the normalization and validation rules on their own.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.licensing.models import WindowsProductKey
from apps.licensing.services.administration import (
    MAX_LABEL_LENGTH,
    MAX_SEATS,
    LicensingValidationError,
    WindowsLicenseService,
    normalize_kms_host,
    normalize_product_key,
)
from apps.organizations.models import Organization
from common.exceptions import AuthenticationError
from tests.apps.licensing.factories import create, product_key


def test_product_keys_are_upper_cased_and_stripped_of_whitespace() -> None:
    """Pasted keys with spaces, tabs or newlines are accepted."""
    assert normalize_product_key(" k0001-aaaaa\n-bbbbb-ccccc-\tddddd ") == (
        "K0001-AAAAA-BBBBB-CCCCC-DDDDD"
    )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "K0001-AAAAA-BBBBB-CCCCC-DDDD",
        "K0001-AAAAA-BBBBB-CCCCC-DDDDDD",
        "K0001-AAAAA-BBBBB-CCCCC-DDDD!",
    ],
)
def test_malformed_product_keys_are_refused(value: str) -> None:
    """Exactly five groups of five letters or digits."""
    with pytest.raises(LicensingValidationError) as raised:
        normalize_product_key(value)

    assert raised.value.code == "windows_key_invalid"


@pytest.mark.parametrize(
    "value",
    [
        "kms.example.com",
        "kms.example.com.",
        "kms:1",
        "kms:65535",
        "10.0.0.5:1688",
        "[2001:db8::1]",
        "[2001:db8::1]:1688",
        "a" * 63 + ".example.com",
    ],
)
def test_kms_hosts_with_optional_ports_are_accepted(value: str) -> None:
    """Names, IPv4 and bracketed IPv6 addresses, with an optional port."""
    assert normalize_kms_host(f"  {value} ") == value


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_empty_kms_host_clears_it(value: str | None) -> None:
    """No host means the default discovery."""
    assert normalize_kms_host(value) == ""


@pytest.mark.parametrize(
    "value",
    [
        "kms:0",
        "kms:65536",
        "kms:port",
        "kms:",
        "-kms.example.com",
        "kms-.example.com",
        "kms_host.example.com",
        "a" * 64 + ".example.com",
        ".".join(["abcdefghij"] * 24),
        "[2001:db8::1",
        "[2001:db8::1]1688",
        "[not-an-address]:1688",
        "2001:db8::1",
        "kms.example.com/path",
    ],
)
def test_invalid_kms_hosts_are_refused(value: str) -> None:
    """Ports, labels, lengths and IPv6 brackets are checked."""
    with pytest.raises(LicensingValidationError, match="KMS host"):
        normalize_kms_host(value)


def test_only_admins_administer_licenses(
    licenses: WindowsLicenseService, organization: Organization, member: Any
) -> None:
    """Every operation starts with the admin check."""
    with pytest.raises(AuthenticationError):
        licenses.licensing(org_id=organization.id, user=member)
    with pytest.raises(AuthenticationError):
        licenses.add_key(
            org_id=organization.id, user=member, product_key=product_key(1)
        )
    assert not WindowsProductKey.objects.exists()


def test_labels_and_seats_are_bounded(
    licenses: WindowsLicenseService, organization: Organization, admin: Any
) -> None:
    """Labels are trimmed and at most 255 characters; seats 1..100000."""
    view = licenses.add_key(
        org_id=organization.id,
        user=admin,
        product_key=product_key(1),
        label=" Pool A ",
        seats=MAX_SEATS,
    )
    assert (view.label, view.seats) == ("Pool A", MAX_SEATS)

    with pytest.raises(LicensingValidationError, match="label"):
        licenses.update_key(
            org_id=organization.id,
            user=admin,
            key_id=view.id,
            changes={"label": "x" * (MAX_LABEL_LENGTH + 1)},
        )
    with pytest.raises(LicensingValidationError, match="seats"):
        licenses.update_key(
            org_id=organization.id,
            user=admin,
            key_id=view.id,
            changes={"seats": MAX_SEATS + 1},
        )
    with pytest.raises(LicensingValidationError, match="user_license_seats"):
        licenses.update_policy(
            org_id=organization.id,
            user=admin,
            changes={"user_license_seats": MAX_SEATS + 1},
        )


def test_seats_in_use_name_the_workspaces_in_singular_and_plural(
    licenses: WindowsLicenseService,
    organization: Organization,
    admin: Any,
    member: Any,
    runner: Any,
) -> None:
    """The refusal says how many workspaces use the key."""
    from common.exceptions import ConflictError

    key = licenses.add_key(
        org_id=organization.id, user=admin, product_key=product_key(1), seats=3
    )
    create(runner, member)

    with pytest.raises(ConflictError, match=r"^1 workspace uses this key"):
        licenses.delete_key(org_id=organization.id, user=admin, key_id=key.id)

    create(runner, member)
    with pytest.raises(ConflictError, match=r"^2 workspaces use this key"):
        licenses.update_key(
            org_id=organization.id, user=admin, key_id=key.id, changes={"seats": 1}
        )


def test_policy_changes_leave_unsent_fields_alone(
    licenses: WindowsLicenseService, organization: Organization, admin: Any
) -> None:
    """A partial update changes only the given fields; None clears the cap."""
    licenses.update_policy(
        org_id=organization.id,
        user=admin,
        changes={"mode": "per_user", "max_running": 4, "kms_host": "kms:1688"},
    )
    view = licenses.update_policy(
        org_id=organization.id, user=admin, changes={"max_running": None}
    )

    assert (view.mode, view.max_running, view.kms_host) == (
        "per_user",
        None,
        "kms:1688",
    )
