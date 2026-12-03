from __future__ import annotations

import re
import uuid

import pytest

from apps.accounts.tests.factories import create_user
from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.organizations.models import Organization
from common.exceptions import ConflictError


@pytest.mark.django_db
def test_create_service_accepts_file_target_path() -> None:
    service = CredentialServiceSvc().create_service(
        ServiceDefinition(
            name="OpenAI Codex Auth",
            slug="openai-codex-auth-custom",
            description="Codex auth file",
            credential_type=CredentialType.FILE,
            target_path="~/.codex/auth.json",
            label="auth.json",
        )
    )

    assert service.credential_type == "file"
    assert service.target_path == "~/.codex/auth.json"
    assert service.env_var_name == ""


@pytest.mark.django_db
def test_create_service_rejects_invalid_file_target_path() -> None:
    with pytest.raises(
        ValueError,
        match=re.escape("target_path must not contain empty, '.' or '..' segments"),
    ):
        CredentialServiceSvc().create_service(
            ServiceDefinition(
                name="Broken File Credential",
                slug="broken-file-credential",
                credential_type=CredentialType.FILE,
                target_path="../secrets/auth.json",
                label="auth.json",
            )
        )


@pytest.mark.django_db
def test_resolve_credentials_includes_file_entries() -> None:
    user = create_user(email="file-user@test.local", password="secret")
    organization = Organization.objects.create(
        name="Files",
        slug=f"files-{uuid.uuid4().hex[:8]}",
    )
    service = CredentialService.objects.create(
        name="OpenAI Codex Auth",
        slug=f"codex-auth-{uuid.uuid4().hex[:8]}",
        credential_type="file",
        target_path="~/.codex/auth.json",
        label="auth.json",
    )

    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )
    credential = CredentialSvc().create_org_credential(
        organization_id=organization.id,
        service_id=service.id,
        name="Codex Auth",
        value='{"access_token":"xyz"}',
        user=user,
    )

    resolved = CredentialSvc().resolve_credentials(
        [credential.id],
        org_id=organization.id,
        user=user,
    )

    assert resolved.env_vars == {}
    assert resolved.ssh_keys == []
    assert len(resolved.files) == 1
    assert resolved.files[0].target_path == "~/.codex/auth.json"
    assert resolved.files[0].content == '{"access_token":"xyz"}'


@pytest.mark.django_db
def test_resolve_credentials_rejects_multiple_credentials_for_same_service() -> None:
    user = create_user(
        email="duplicate-user@test.local",
        password="secret",
    )
    organization = Organization.objects.create(
        name="Duplicates",
        slug=f"duplicates-{uuid.uuid4().hex[:8]}",
    )
    service = CredentialService.objects.create(
        name="GitHub",
        slug=f"github-{uuid.uuid4().hex[:8]}",
        credential_type="env",
        env_var_name="GITHUB_TOKEN",
        label="Personal Access Token",
    )

    credential_svc = CredentialSvc()
    personal_credential = credential_svc.create_personal_credential(
        service_id=service.id,
        name="Personal GitHub",
        value="ghp-personal",
        user=user,
    )
    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )
    org_credential = credential_svc.create_org_credential(
        organization_id=organization.id,
        service_id=service.id,
        name="Org GitHub",
        value="ghp-org",
        user=user,
    )

    with pytest.raises(
        ConflictError,
        match="Only one credential per credential service",
    ):
        credential_svc.resolve_credentials(
            [personal_credential.id, org_credential.id],
            org_id=organization.id,
            user=user,
        )
