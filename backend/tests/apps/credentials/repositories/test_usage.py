"""Persistence of the website-login usage log."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.credentials.domain import CredentialUse
from apps.credentials.models import Credential, CredentialService, CredentialUsage
from apps.credentials.repositories.usage import CredentialUsageRepository
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def _use(credential: Credential, user_id: int, result: str, workspace: uuid.UUID):
    return CredentialUsageRepository.create(
        CredentialUse(
            credential_id=credential.id,
            user_id=user_id,
            workspace_id=workspace,
            workspace_name="dev",
            chat_id=None,
            origin="https://a.test",
            result=result,
        )
    )


def test_lists_uses_newest_first_and_marks_fills_per_workspace() -> None:
    owner = create_user(email="usage-owner@test.local", password="secret")
    other = create_user(email="usage-other@test.local", password="secret")
    credential = Credential.objects.create(
        user=owner,
        service=CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID),
        name="Login",
        encrypted_value="x",
    )
    workspace = uuid.uuid4()
    assert CredentialUsageRepository.fill_marker(workspace) == (0, None)
    first = _use(credential, owner.id, "submitted", workspace)
    CredentialUsage.objects.filter(id=first.id).update(
        created_at=timezone.now() - timedelta(minutes=1)
    )
    second = _use(credential, other.id, "filled", workspace)
    _use(credential, other.id, "origin_not_allowed", workspace)
    _use(credential, owner.id, "submitted", uuid.uuid4())

    newest = CredentialUsageRepository.list_for_credential(
        credential.id, user_id=None, limit=2
    )
    own = CredentialUsageRepository.list_for_credential(
        credential.id, user_id=other.id, limit=10
    )
    fills = CredentialUsageRepository.filled_in_workspace(workspace)

    assert len(newest) == 2
    assert {use.user_id for use in own} == {other.id}
    assert [used for _credential, used in fills] == [
        CredentialUsage.objects.get(id=first.id).created_at,
        second.created_at,
    ]
    count, latest = CredentialUsageRepository.fill_marker(workspace)
    assert (count, latest) == (2, second.created_at)
