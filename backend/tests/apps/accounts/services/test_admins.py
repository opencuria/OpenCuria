"""The admin a fresh deployment starts with and who administers the instance."""

from __future__ import annotations

import pytest

from apps.accounts.services.admins import (
    admin_exists,
    ensure_admin,
    is_instance_admin,
    list_instance_admins,
    require_instance_admin,
)
from common.exceptions import AuthenticationError
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_a_new_admin_is_a_staff_superuser_with_the_password() -> None:
    assert not admin_exists("root@example.com")

    admin = ensure_admin("root@example.com", "first-pass")

    assert admin_exists("root@example.com")
    assert (admin.username, admin.is_staff, admin.is_superuser) == (
        "root@example.com",
        True,
        True,
    )
    assert admin.check_password("first-pass")


def test_an_existing_user_is_promoted_and_keeps_its_password_unless_given() -> None:
    user = create_user(email="ops@example.com", password="own-pass")
    assert admin_exists("ops@example.com")
    assert not admin_exists("OPS@example.com")

    promoted = ensure_admin("ops@example.com", "")
    promoted.refresh_from_db()
    assert (promoted.pk, promoted.is_staff, promoted.is_superuser) == (
        user.pk,
        True,
        True,
    )
    assert promoted.check_password("own-pass")

    ensure_admin("ops@example.com", "new-pass").refresh_from_db()
    user.refresh_from_db()
    assert user.check_password("new-pass")


@pytest.mark.parametrize(
    ("superuser", "active", "expected"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_instance_admins_are_the_active_superusers(
    superuser: bool, active: bool, expected: bool
) -> None:
    user = create_user(
        "root@example.com", "pw", is_superuser=superuser, is_active=active
    )

    assert is_instance_admin(user) is expected
    assert list_instance_admins() == ([user] if expected else [])
    if expected:
        require_instance_admin(user)
    else:
        with pytest.raises(AuthenticationError, match="instance admin"):
            require_instance_admin(user)
