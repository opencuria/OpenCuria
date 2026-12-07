"""Tests for the Windows licensing models: constraints and admin labels."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import IntegrityError, transaction

from apps.licensing.models import (
    WindowsLicensePolicy,
    WindowsProductKey,
    WindowsUserLicense,
    WindowsWorkspaceLicense,
)
from apps.organizations.models import Organization

pytestmark = pytest.mark.django_db


def _key(organization: Organization, fingerprint: str, seats: int = 1) -> Any:
    return WindowsProductKey.objects.create(
        organization=organization,
        encrypted_key="ciphertext",
        key_suffix="DDDDD",
        fingerprint=fingerprint,
        seats=seats,
    )


def test_a_key_is_stored_once_per_organization(organization: Organization) -> None:
    """The fingerprint is unique within the organization, not across them."""
    _key(organization, "f" * 64)
    other = Organization.objects.create(name="Other", slug="licensing-models-other")

    with pytest.raises(IntegrityError), transaction.atomic():
        _key(organization, "f" * 64)
    assert _key(other, "f" * 64).organization_id == other.id


def test_a_key_has_at_least_one_seat(organization: Organization) -> None:
    """Zero seats are refused by the database."""
    with pytest.raises(IntegrityError), transaction.atomic():
        _key(organization, "a" * 64, seats=0)


def test_a_member_holds_one_user_license_per_organization(
    organization: Organization, member: Any, admin: Any
) -> None:
    """Granting twice is refused; the creator may be deleted later."""
    WindowsUserLicense.objects.create(
        organization=organization, user=member, created_by=admin
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        WindowsUserLicense.objects.create(organization=organization, user=member)

    admin.delete()
    license_row = WindowsUserLicense.objects.get(user=member)
    assert license_row.created_by_id is None


def test_string_forms_never_contain_the_key(organization: Organization) -> None:
    """Admin labels show the key suffix only."""
    key = _key(organization, "b" * 64, seats=3)
    policy = WindowsLicensePolicy(organization=organization, mode="per_user")

    assert str(key) == "WindowsProductKey(…DDDDD, seats=3)"
    assert "ciphertext" not in str(key)
    assert str(policy) == f"WindowsLicensePolicy(org={organization.id}, per_user)"
    assert str(WindowsUserLicense(organization=organization, user_id=7)) == (
        f"WindowsUserLicense(org={organization.id}, user=7)"
    )
    workspace_license = WindowsWorkspaceLicense(kind="device_key")
    assert str(workspace_license).endswith(", device_key)")


def test_only_product_key_seats_reference_a_key(
    organization: Organization, runner: Any, member: Any
) -> None:
    """A device_key license needs a key; other kinds must not have one."""
    from tests.apps.runners.factories import create_workspace

    key = _key(organization, "c" * 64)
    workspace = create_workspace(runner=runner, name="win", created_by=member)
    refused = [
        {"kind": "device_key", "product_key": None},
        {"kind": "user", "product_key": key},
        {"kind": "unlicensed", "product_key": key},
    ]

    for fields in refused:
        with pytest.raises(IntegrityError), transaction.atomic():
            WindowsWorkspaceLicense.objects.create(workspace=workspace, **fields)
    seat = WindowsWorkspaceLicense.objects.create(
        workspace=workspace, kind="device_key", product_key=key
    )
    assert seat.product_key_id == key.id
