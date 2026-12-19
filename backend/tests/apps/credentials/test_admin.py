"""The Django admin of the credentials app."""

from __future__ import annotations

import pytest
from django.contrib.admin.sites import site
from django.test import RequestFactory

from apps.credentials.admin import CredentialServiceAdmin
from apps.credentials.models import CredentialService
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from tests.apps.accounts.factories import create_user


@pytest.mark.django_db
def test_staff_cannot_change_or_delete_the_built_in_website_login_service() -> None:
    request = RequestFactory().get("/")
    request.user = create_user(
        email="staff@admin.test", password="secret", is_staff=True, is_superuser=True
    )
    admin = CredentialServiceAdmin(CredentialService, site)
    built_in = CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID)
    other = CredentialService.objects.exclude(id=WEBSITE_LOGIN_SERVICE_ID).first()

    assert not admin.has_change_permission(request, built_in)
    assert not admin.has_delete_permission(request, built_in)
    assert admin.has_change_permission(request, other)
    assert admin.has_delete_permission(request, other)
