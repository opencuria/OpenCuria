"""Tests for the credential models: ownership and scope constraints."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.credentials.enums import CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
    OrgCredentialServiceActivation,
)
from apps.organizations.models import Organization
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def _service(slug: str, **fields: object) -> CredentialService:
    return CredentialService.objects.create(
        name=slug.title(), slug=slug, credential_type=CredentialType.ENV, **fields
    )


def _refused(**fields: object) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        CredentialService.objects.create(
            name="x", credential_type=CredentialType.ENV, **fields
        )


def test_a_service_is_global_organization_or_personal_never_both() -> None:
    """Organization and owner are mutually exclusive."""
    organization = Organization.objects.create(name="Org", slug="models-scope")
    owner = create_user("models-owner@example.com")

    _refused(slug="both", organization=organization, owner=owner)


def test_service_slugs_are_unique_per_scope() -> None:
    """One slug per global catalog, organization and owner."""
    organization = Organization.objects.create(name="Org", slug="models-slugs")
    owner = create_user("slug-owner@example.com")
    _service("same")
    _service("same", organization=organization)
    _service("same", owner=owner)

    _refused(slug="same")
    _refused(slug="same", organization=organization)
    _refused(slug="same", owner=owner)
    other = Organization.objects.create(name="Other", slug="models-slugs-2")
    assert _service("same", organization=other).slug == "same"


def test_a_credential_belongs_to_exactly_one_user_or_organization() -> None:
    """Neither owner and both owners are refused."""
    service = _service("owned")
    user = create_user("cred-owner@example.com")
    organization = Organization.objects.create(name="Org", slug="models-owner")

    for owner in ({}, {"user": user, "organization": organization}):
        with pytest.raises(IntegrityError), transaction.atomic():
            Credential.objects.create(
                service=service, name="c", encrypted_value="x", **owner
            )
    assert (
        Credential.objects.create(
            service=service, name="c", encrypted_value="x", user=user
        ).organization_id
        is None
    )


def test_string_forms_never_contain_secrets() -> None:
    """Admin labels name things, never values or client secrets."""
    service = _service("labels")
    user = create_user("labels@example.com")
    organization = Organization.objects.create(name="Org", slug="models-labels")
    credential = Credential.objects.create(
        service=service, name="Deploy", encrypted_value="ciphertext", user=user
    )
    registration = McpOAuthClientRegistration.objects.create(
        server_url="https://mcp.example/mcp",
        callback_url="https://app.example/cb",
        issuer="https://auth.example",
        client_id="client",
        encrypted_client_secret="secret-ciphertext",
        authorization_endpoint="https://auth.example/authorize",
        token_endpoint="https://auth.example/token",
    )
    state = McpOAuthAuthorizationState(
        server_url="https://mcp.example/mcp",
        state_hash="h",
        expires_at=timezone.now() + timedelta(minutes=1),
    )
    activation = OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )

    assert str(service) == "Labels"
    assert str(credential) == "Deploy (Labels)"
    assert str(registration) == "https://auth.example for https://mcp.example/mcp"
    assert str(state) == "OAuth authorization for https://mcp.example/mcp"
    assert str(activation) == (
        f"OrgCredServiceActivation(org={organization.id}, svc={service.id})"
    )
    assert "ciphertext" not in str(credential) + str(registration)


def test_one_activation_per_organization_and_service() -> None:
    """Activating twice is refused by the database."""
    service = _service("activated")
    organization = Organization.objects.create(name="Org", slug="models-act")
    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        OrgCredentialServiceActivation.objects.create(
            organization=organization, credential_service=service
        )
