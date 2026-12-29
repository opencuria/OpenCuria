"""Transactional tests leave the rows of the migrated database behind."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission
from django.test import TransactionTestCase

from apps.accounts.models import User
from tests.support.seeded_rows import keep_seeded_rows


@pytest.mark.django_db
def test_the_rows_of_the_migrations_return_and_all_others_go():
    restore = keep_seeded_rows(schema="seeded_by_test")
    seeded = list(Permission.objects.order_by("pk").values())
    assert seeded
    User.objects.create_user(username="left-over", email="left-over@example.com")
    Permission.objects.all().delete()

    restore(TransactionTestCase())

    assert list(Permission.objects.order_by("pk").values()) == seeded
    assert not User.objects.exists()
