"""Persistence of credential services, credentials and their activations."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field, fields

from django.db import IntegrityError, transaction
from django.db.models import F, Q, QuerySet, Value
from django.db.models.functions import Concat
from django.utils import timezone

from apps.accounts.models import User
from apps.credentials.domain import (
    ProviderSecretBinding,
    ProviderSecretScope,
    ServiceDefinition,
)
from apps.credentials.enums import SERVER_SIDE_CREDENTIAL_TYPES, CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)
from common.exceptions import ConflictError


@dataclass(frozen=True)
class CredentialMaterial:
    """What a new credential stores: its service, name and encrypted value.

    ``public_key`` is the OpenSSH public key of an ``ssh_key`` credential;
    ``username`` and ``allowed_origins`` belong to a website login.
    """

    service: CredentialService
    name: str
    encrypted_value: str
    public_key: str = ""
    username: str = ""
    allowed_origins: list[str] = field(default_factory=list[str])


def _material_columns(material: CredentialMaterial) -> dict[str, object]:
    """Return the columns of *material*; the service row is passed, never copied.

    ``dataclasses.asdict`` would deep-copy the service model instance and its
    cached relations.
    """
    return {column.name: getattr(material, column.name) for column in fields(material)}


def _provider_slug(provider: str) -> str:
    return f"provider-account-{provider}"


def _live_binding(binding: ProviderSecretBinding) -> Q:
    """Match an internal secret bound to the live account of *binding*."""
    return Q(
        service__credential_type="provider_secret",
        service__slug=_provider_slug(binding.provider),
        service__organization_id=binding.organization_id,
        organization_id=binding.organization_id if binding.user_id is None else None,
        user_id=binding.user_id,
        provider_accounts__id=binding.account_id,
        provider_accounts__organization_id=binding.organization_id,
        provider_accounts__user_id=binding.user_id,
        provider_accounts__provider=binding.provider,
        provider_accounts__deleted_at__isnull=True,
    )


class CredentialServiceRepository:
    """Data access for global and organization-owned service definitions."""

    @staticmethod
    def list_all() -> QuerySet[CredentialService]:
        """Return every attachable service (internal provider services excluded)."""
        return CredentialService.objects.exclude(credential_type="provider_secret")

    @staticmethod
    def list_visible_to_org(
        org_id: uuid.UUID, user_id: int | None = None
    ) -> QuerySet[CredentialService]:
        """Global and organization services, plus *user_id*'s personal ones."""
        shared = Q(owner__isnull=True) & (
            Q(organization__isnull=True) | Q(organization_id=org_id)
        )
        visible = shared | Q(owner_id=user_id) if user_id is not None else shared
        return (
            CredentialService.objects.filter(visible)
            .exclude(credential_type="provider_secret")
            .order_by("name")
        )

    @staticmethod
    def get_by_id(service_id: uuid.UUID) -> CredentialService | None:
        """Return an attachable service by id, or None."""
        return (
            CredentialService.objects.filter(id=service_id)
            .exclude(credential_type="provider_secret")
            .first()
        )

    @staticmethod
    def get_visible_by_id(
        service_id: uuid.UUID, org_id: uuid.UUID, user_id: int | None = None
    ) -> CredentialService | None:
        """Return the service if it is visible in the org (and to *user_id*)."""
        return (
            CredentialServiceRepository.list_visible_to_org(org_id, user_id)
            .filter(id=service_id)
            .first()
        )

    @staticmethod
    def get_personal_by_slug(slug: str, owner_id: int) -> CredentialService | None:
        """Return *owner_id*'s personal service with *slug*, or None."""
        return CredentialService.objects.filter(slug=slug, owner_id=owner_id).first()

    @staticmethod
    def get_global_by_slug(slug: str) -> CredentialService | None:
        """Return the global service with *slug*, or None."""
        return (
            CredentialService.objects.exclude(credential_type="provider_secret")
            .filter(slug=slug, organization__isnull=True, owner__isnull=True)
            .first()
        )

    @staticmethod
    def get_org_by_slug(slug: str, org_id: uuid.UUID) -> CredentialService | None:
        """Return the organization's service with *slug*, or None."""
        return (
            CredentialService.objects.exclude(credential_type="provider_secret")
            .filter(slug=slug, organization_id=org_id)
            .first()
        )

    @staticmethod
    def create_internal_provider_secret_service(
        *, organization_id: uuid.UUID, provider: str
    ) -> CredentialService:
        """Create/get the internal provider service without adopting a collision."""
        slug = _provider_slug(provider)
        try:
            with transaction.atomic():
                service, _created = CredentialService.objects.get_or_create(
                    organization_id=organization_id,
                    slug=slug,
                    defaults={
                        "name": f"Provider account ({provider})",
                        "description": "Internal provider-account secret storage.",
                        "credential_type": "provider_secret",
                        "env_var_name": "",
                        "target_path": "",
                        "label": "Provider account",
                    },
                )
        except IntegrityError:
            service = CredentialService.objects.get(
                organization_id=organization_id, slug=slug
            )
        if service.credential_type != "provider_secret":
            raise ConflictError("Reserved provider-account service slug is occupied")
        return service

    @staticmethod
    def create(
        definition: ServiceDefinition,
        *,
        organization_id: uuid.UUID | None = None,
        owner: User | None = None,
    ) -> CredentialService:
        """Create a global, organization (*organization_id*) or personal service."""
        return CredentialService.objects.create(
            **asdict(definition), organization_id=organization_id, owner=owner
        )


class CredentialRepository:
    """Data access for credentials."""

    @staticmethod
    def list_for_user_in_org(user_id: int, org_id: uuid.UUID) -> QuerySet[Credential]:
        """Return the user's personal and the org's credentials of visible services."""
        return (
            Credential.objects.filter(Q(user_id=user_id) | Q(organization_id=org_id))
            .filter(
                Q(service__organization__isnull=True)
                | Q(service__organization_id=org_id)
            )
            .exclude(service__credential_type="provider_secret")
            .select_related("service", "user", "organization", "oauth_registration")
        )

    @staticmethod
    def ids_for_workspaces(
        workspace_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Read ordered ordinary attachment IDs without loading secret values."""
        grouped: dict[uuid.UUID, list[uuid.UUID]] = {
            workspace_id: [] for workspace_id in workspace_ids
        }
        if not grouped:
            return grouped
        rows = (
            Credential.objects.filter(workspaces__id__in=grouped)
            .exclude(service__credential_type="provider_secret")
            .values_list("workspaces__id", "id")
        )
        for workspace_id, credential_id in rows:
            grouped[workspace_id].append(credential_id)
        return grouped

    @staticmethod
    def material_ids_for_workspace(workspace_id: uuid.UUID) -> set[uuid.UUID]:
        """Read attached IDs a runner writes to disk, without secret values."""
        return set(
            Credential.objects.filter(workspaces__id=workspace_id)
            .exclude(service__credential_type__in=SERVER_SIDE_CREDENTIAL_TYPES)
            .values_list("id", flat=True)
        )

    @staticmethod
    def list_for_workspace(
        workspace_id: uuid.UUID, *, include_internal: bool = False
    ) -> list[Credential]:
        """Load ordered attachments, optionally including rows for internal audits."""
        credentials = (
            Credential.objects.filter(workspaces__id=workspace_id)
            .select_related("service", "oauth_registration", "user", "organization")
            .order_by("-created_at")
        )
        if not include_internal:
            credentials = credentials.exclude(
                service__credential_type="provider_secret"
            )
        return list(credentials)

    @staticmethod
    def get_by_id(credential_id: uuid.UUID) -> Credential | None:
        """Return an ordinary credential with its relations, or None."""
        return (
            Credential.objects.filter(id=credential_id)
            .exclude(service__credential_type="provider_secret")
            .select_related("service", "user", "organization", "oauth_registration")
            .first()
        )

    @staticmethod
    def list_by_ids(credential_ids: list[uuid.UUID]) -> list[Credential]:
        """Return the ordinary credentials among *credential_ids*."""
        return list(
            Credential.objects.filter(id__in=credential_ids)
            .exclude(service__credential_type="provider_secret")
            .select_related("service", "user", "organization", "oauth_registration")
        )

    @staticmethod
    def create_internal_provider_secret(
        scope: ProviderSecretScope,
        *,
        service: CredentialService,
        name: str,
        encrypted_value: str,
        created_by: User | None,
    ) -> Credential:
        """Create a hidden, scope-matched provider secret."""
        return Credential.objects.create(
            organization_id=scope.organization_id if scope.user_id is None else None,
            user_id=scope.user_id,
            service=service,
            name=name,
            encrypted_value=encrypted_value,
            created_by=created_by,
        )

    @staticmethod
    def _bound_provider_secrets() -> QuerySet[Credential]:
        """Match each secret to its live account, provider and ownership scope.

        Aliases keep all account predicates on the same reverse-relation join,
        including when callers add further filters to the queryset.
        """
        return (
            Credential.objects.alias(
                bound_account_id=F("provider_accounts__id"),
                bound_org_id=F("provider_accounts__organization_id"),
                bound_user_id=F("provider_accounts__user_id"),
                bound_provider=F("provider_accounts__provider"),
                bound_deleted_at=F("provider_accounts__deleted_at"),
            )
            .filter(
                service__credential_type="provider_secret",
                service__slug=Concat(Value("provider-account-"), F("bound_provider")),
                service__organization_id=F("bound_org_id"),
                bound_deleted_at__isnull=True,
            )
            .filter(
                Q(
                    bound_user_id__isnull=True,
                    user_id__isnull=True,
                    organization_id=F("bound_org_id"),
                )
                | Q(
                    bound_user_id__isnull=False,
                    user_id=F("bound_user_id"),
                    organization_id__isnull=True,
                )
            )
        )

    @staticmethod
    def get_internal_provider_secret(
        credential_id: uuid.UUID, binding: ProviderSecretBinding
    ) -> Credential | None:
        """Fetch only a secret bound to the exact provider account and scope."""
        return (
            CredentialRepository._bound_provider_secrets()
            .filter(
                id=credential_id,
                bound_account_id=binding.account_id,
                bound_org_id=binding.organization_id,
                bound_user_id=binding.user_id,
                bound_provider=binding.provider,
            )
            .select_related("service")
            .first()
        )

    @staticmethod
    def get_bound_provider_secrets(
        *, organization_id: uuid.UUID, user_id: int, account_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """Read encrypted values for visible, correctly bound accounts in one query."""
        if not account_ids:
            return {}
        query = (
            CredentialRepository._bound_provider_secrets()
            .filter(bound_account_id__in=account_ids, bound_org_id=organization_id)
            .filter(Q(bound_user_id__isnull=True) | Q(bound_user_id=user_id))
            .annotate(account_id=F("bound_account_id"))
        )
        return dict(query.values_list("account_id", "encrypted_value"))

    @staticmethod
    def reassign_internal_provider_secret(
        credential_id: uuid.UUID, binding: ProviderSecretBinding, *, user_id: int | None
    ) -> bool:
        """Move a secret bound to *binding* (the old scope) to *user_id*'s scope."""
        credential = Credential.objects.filter(
            _live_binding(binding), id=credential_id
        ).first()
        if credential is None:
            return False
        credential.organization_id = (
            binding.organization_id if user_id is None else None
        )
        credential.user_id = user_id
        credential.save(update_fields=["organization_id", "user_id", "updated_at"])
        return True

    @staticmethod
    def update_internal_provider_secret(
        credential_id: uuid.UUID, encrypted_value: str, binding: ProviderSecretBinding
    ) -> bool:
        """Replace encrypted JSON only for a correctly bound provider secret."""
        return (
            Credential.objects.filter(_live_binding(binding), id=credential_id).update(
                encrypted_value=encrypted_value, updated_at=timezone.now()
            )
            == 1
        )

    @staticmethod
    def delete_internal_provider_secret(
        credential_id: uuid.UUID, binding: ProviderSecretBinding
    ) -> None:
        """Delete one internal secret only through its live owning account."""
        Credential.objects.filter(_live_binding(binding), id=credential_id).delete()

    @staticmethod
    def get_many_internal_provider_secrets(
        credential_ids: list[uuid.UUID],
    ) -> list[Credential]:
        """Detect server-only provider secrets in untrusted public ID input."""
        return list(
            Credential.objects.filter(
                id__in=credential_ids,
                service__credential_type="provider_secret",
            ).only("id")
        )

    @staticmethod
    def create_personal(user: User, material: CredentialMaterial) -> Credential:
        """Create a personal credential owned (and created) by *user*."""
        return Credential.objects.create(
            **_material_columns(material), user=user, created_by=user
        )

    @staticmethod
    def create_org(
        organization_id: uuid.UUID, material: CredentialMaterial, *, created_by: User
    ) -> Credential:
        """Create an organization credential that *created_by* added."""
        return Credential.objects.create(
            **_material_columns(material),
            organization_id=organization_id,
            created_by=created_by,
        )

    @staticmethod
    def update(
        credential: Credential,
        *,
        name: str | None = None,
        encrypted_value: str | None = None,
        username: str | None = None,
        allowed_origins: list[str] | None = None,
    ) -> Credential:
        """Change the name, encrypted value or login fields; None keeps a field."""
        columns = ["updated_at"]
        changes = {
            "name": name,
            "encrypted_value": encrypted_value,
            "username": username,
            "allowed_origins": allowed_origins,
        }
        for column, value in changes.items():
            if value is not None:
                setattr(credential, column, value)
                columns.append(column)
        credential.save(update_fields=columns)
        return credential

    @staticmethod
    def website_logins_for_workspace(workspace_id: uuid.UUID) -> list[Credential]:
        """Return the website logins attached to a workspace, oldest first."""
        return list(
            Credential.objects.filter(
                workspaces__id=workspace_id,
                service__credential_type=CredentialType.WEBSITE_LOGIN,
            )
            .select_related("service")
            .order_by("created_at")
        )

    @staticmethod
    def delete(credential_id: uuid.UUID) -> int:
        """Delete an ordinary credential; internal provider secrets stay server-only."""
        count, _ = (
            Credential.objects.filter(id=credential_id)
            .exclude(service__credential_type="provider_secret")
            .delete()
        )
        return count

    @staticmethod
    def get_many_by_ids(
        credential_ids: list[uuid.UUID], *, org_id: uuid.UUID, user_id: int
    ) -> list[Credential]:
        """Return the org's and *user_id*'s ordinary credentials among the ids."""
        return list(
            Credential.objects.filter(id__in=credential_ids)
            .filter(Q(organization_id=org_id) | Q(user_id=user_id))
            .exclude(service__credential_type="provider_secret")
            .select_related("service", "oauth_registration")
        )


class OrgCredentialServiceActivationRepository:
    """Data access for organization service activation rows."""

    @staticmethod
    def activated_service_ids(org_id: uuid.UUID) -> set[uuid.UUID]:
        """Return the ids of the services the organization activated."""
        return set(
            OrgCredentialServiceActivation.objects.filter(
                organization_id=org_id
            ).values_list("credential_service_id", flat=True)
        )

    @staticmethod
    def ensure_activated(org_id: uuid.UUID, service_ids: list[uuid.UUID]) -> None:
        """Activate the services for the organization (idempotent)."""
        if service_ids:
            OrgCredentialServiceActivation.objects.bulk_create(
                [
                    OrgCredentialServiceActivation(
                        organization_id=org_id, credential_service_id=sid
                    )
                    for sid in service_ids
                ],
                ignore_conflicts=True,
            )

    @staticmethod
    def activate_all_global(org_id: uuid.UUID) -> None:
        """Activate every global service for the org, provider secrets included."""
        OrgCredentialServiceActivationRepository.ensure_activated(
            org_id,
            list(
                CredentialService.objects.filter(organization__isnull=True).values_list(
                    "id", flat=True
                )
            ),
        )

    @staticmethod
    def deactivate(org_id: uuid.UUID, service_id: uuid.UUID) -> None:
        """Deactivate the service for the organization."""
        OrgCredentialServiceActivation.objects.filter(
            organization_id=org_id, credential_service_id=service_id
        ).delete()
