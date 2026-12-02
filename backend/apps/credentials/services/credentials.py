"""Credential CRUD, visibility rules and resolution into workspace material."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import structlog

from apps.credentials.enums import SERVER_SIDE_CREDENTIAL_TYPES, CredentialType
from apps.credentials.models import Credential
from apps.credentials.oauth.tokens import oauth_credential_status
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from apps.credentials.services.deletion_guards import collect_deletion_blockers
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.utils import decrypt_value, encrypt_value, generate_ssh_keypair

logger = structlog.get_logger(__name__)


@dataclass
class ResolvedCredentials:
    """Result of resolving a set of credential IDs."""

    env_vars: dict[str, str] = field(default_factory=dict)
    files: list[ResolvedCredentialFile] = field(default_factory=list)
    ssh_keys: list[str] = field(default_factory=list)
    credentials: list = field(default_factory=list)
    oauth_credentials: list[uuid.UUID] = field(default_factory=list, repr=False)

    @property
    def has_material(self) -> bool:
        """Return whether a runner writes anything into the workspace."""
        return bool(self.env_vars or self.files or self.ssh_keys)

    @property
    def material_ids(self) -> set[uuid.UUID]:
        """Return IDs of resolved credentials a runner writes into the workspace."""
        return {
            credential.id
            for credential in self.credentials
            if credential.service.credential_type not in SERVER_SIDE_CREDENTIAL_TYPES
        }


@dataclass(frozen=True)
class ResolvedCredentialFile:
    """A credential file that should exist during workspace operations."""

    target_path: str
    content: str
    mode: int = 0o600


class CredentialSvc:
    """Business logic for credential CRUD and resolution.

    Credentials are owned by either a user (personal) or an organization.
    - Personal credentials: visible across all of a user's organizations;
      only the owner may edit/delete.
    - Org credentials: visible to all org members; only admins may edit/delete.
    """

    def __init__(self) -> None:
        self.credentials = CredentialRepository
        self.service_repo = CredentialServiceRepository

    # -- Queries ------------------------------------------------------------

    def list_credentials(self, user, org_id: uuid.UUID):
        """Return all credentials visible to the user in the given org.

        Includes personal credentials owned by the user and org credentials
        belonging to the organization.
        """
        return list(self.credentials.list_for_user_in_org(user.id, org_id))

    def list_workspace_credentials(
        self, workspace_id: uuid.UUID, *, include_internal: bool = False
    ) -> list[Credential]:
        """Load attachments for an authorized workspace, newest first.

        Runtime validation includes internal rows so it can reject forbidden
        provider-secret attachments rather than silently ignoring them.
        """
        return self.credentials.list_for_workspace(
            workspace_id, include_internal=include_internal
        )

    def workspace_credential_ids_many(
        self, workspace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Return ordinary attachment IDs for already-authorized workspaces."""
        return self.credentials.ids_for_workspaces(workspace_ids)

    def workspace_material_credential_ids(
        self, workspace_id: uuid.UUID
    ) -> set[uuid.UUID]:
        """Return attached IDs a runner writes into the workspace.

        Server-side types (MCP OAuth grants, provider secrets) are excluded;
        compare with :attr:`ResolvedCredentials.material_ids` of a new selection.
        """
        return self.credentials.material_ids_for_workspace(workspace_id)

    # -- Create -------------------------------------------------------------

    def create_personal_credential(
        self,
        *,
        service_id: uuid.UUID,
        name: str | None,
        value: str | None,
        user,
        org_id: uuid.UUID | None = None,
    ):
        """Create a personal credential owned by the user.

        When ``org_id`` is given, the service must be visible in that org
        (global or org-owned); otherwise any existing service resolves.
        """
        service = self._get_service_or_raise(service_id, org_id=org_id, user=user)
        self._assert_service_active(service, org_id)
        if service.credential_type == CredentialType.MCP_OAUTH:
            raise ValueError("MCP OAuth credentials must be created via OAuth connect")

        if not name:
            name = f"{service.name} Credential"

        encrypted, public_key = self._encrypt_for_service(service, value)

        credential = self.credentials.create_personal(
            user=user,
            service=service,
            name=name,
            encrypted_value=encrypted,
            public_key=public_key,
        )
        logger.info(
            "Personal credential created: %s (service=%s, user=%s)",
            credential.id,
            service.name,
            user.id,
        )
        return credential

    def create_org_credential(
        self,
        *,
        organization_id: uuid.UUID,
        service_id: uuid.UUID,
        name: str | None,
        value: str | None,
        user,
    ):
        """Create an org-scoped credential. Caller must verify admin role."""
        service = self._get_service_or_raise(service_id, org_id=organization_id)
        if service.owner_id is not None:
            raise ValueError("Personal credential services take personal credentials")
        self._assert_service_active(service, organization_id)
        if service.credential_type == CredentialType.MCP_OAUTH:
            raise ValueError("MCP OAuth credentials must be created via OAuth connect")

        if not name:
            name = f"{service.name} Credential"

        encrypted, public_key = self._encrypt_for_service(service, value)

        credential = self.credentials.create_org(
            organization_id=organization_id,
            service=service,
            name=name,
            encrypted_value=encrypted,
            public_key=public_key,
            created_by=user,
        )
        logger.info(
            "Org credential created: %s (service=%s, org=%s)",
            credential.id,
            service.name,
            organization_id,
        )
        return credential

    # -- Read ---------------------------------------------------------------

    def get_public_key(
        self,
        credential_id: uuid.UUID,
        *,
        org_id: uuid.UUID,
        user,
    ) -> str:
        """Return the public key for an SSH credential.

        Raises NotFoundError if the credential does not exist, is not
        visible to the user, or has no public key.
        """
        cred = self.credentials.get_by_id(credential_id)
        if cred is None or not self._is_visible(cred, user=user, org_id=org_id):
            raise NotFoundError("Credential", str(credential_id))
        if not cred.public_key:
            raise NotFoundError("PublicKey", str(credential_id))
        return cred.public_key

    def get_visible_credential(
        self, credential_id: uuid.UUID, *, user, org_id: uuid.UUID
    ) -> Credential:
        """Return a credential the user may use in this org, or raise."""
        cred = self.credentials.get_by_id(credential_id)
        if (
            cred is None
            or cred.service.credential_type == CredentialType.PROVIDER_SECRET
            or not self._is_visible(cred, user=user, org_id=org_id)
        ):
            raise NotFoundError("Credential", str(credential_id))
        return cred

    def list_by_ids(self, credential_ids: list[uuid.UUID]) -> list[Credential]:
        """Load credentials (with service) for server-side resolution only."""
        return self.credentials.list_by_ids(credential_ids)

    def can_edit(self, credential, *, user, org_id: uuid.UUID, is_admin: bool) -> bool:
        """Whether the user may change the credential's value."""
        try:
            self._assert_can_edit(
                credential, user=user, org_id=org_id, is_admin=is_admin
            )
        except (AuthenticationError, NotFoundError):
            return False
        return True

    # -- Update -------------------------------------------------------------

    def update_credential(
        self,
        *,
        credential_id: uuid.UUID,
        org_id: uuid.UUID,
        user,
        is_admin: bool,
        name: str | None = None,
        value: str | None = None,
    ):
        """Update a credential's name and/or value.

        Ownership rules:
        - Personal credential: only the owner may edit.
        - Org credential: only org admins may edit.
        """
        cred = self.credentials.get_by_id(credential_id)
        if (
            cred is None
            or cred.service.credential_type == CredentialType.PROVIDER_SECRET
            or not self._is_visible(cred, user=user, org_id=org_id)
        ):
            raise NotFoundError("Credential", str(credential_id))

        self._assert_can_edit(cred, user=user, org_id=org_id, is_admin=is_admin)

        if (
            cred.service.credential_type == CredentialType.MCP_OAUTH
            and value is not None
        ):
            raise ValueError("MCP OAuth tokens can only be updated via OAuth connect")
        encrypted = encrypt_value(value) if value else None
        if (
            encrypted is not None
            and cred.service.credential_type == CredentialType.PROVIDER_SECRET
        ):
            raise NotFoundError("Credential", str(credential_id))
        return self.credentials.update(cred, name=name, encrypted_value=encrypted)

    # -- Delete -------------------------------------------------------------

    def delete_credential(
        self,
        credential_id: uuid.UUID,
        *,
        org_id: uuid.UUID,
        user,
        is_admin: bool,
    ) -> None:
        """Delete a credential.

        Ownership rules:
        - Personal credential: only the owner may delete.
        - Org credential: only org admins may delete.

        Deletion is blocked (409 ``plugin_credentials_in_use``) when a
        deletion guard reports the credential as required for an
        *effective* plugin activation of any workspace it is attached to —
        deleting would silently break the runtime. Re-attach-free personal
        credentials and unused credentials delete normally. Updating the
        value (PATCH) never blocks: the attachment stays intact.
        """
        cred = self.credentials.get_by_id(credential_id)
        if (
            cred is None
            or cred.service.credential_type == CredentialType.PROVIDER_SECRET
            or not self._is_visible(cred, user=user, org_id=org_id)
        ):
            raise NotFoundError("Credential", str(credential_id))

        self._assert_can_edit(cred, user=user, org_id=org_id, is_admin=is_admin)
        gaps = collect_deletion_blockers(cred, org_id=org_id)
        if gaps:
            raise ConflictError(
                "Cannot delete credential required by active workspace "
                "plugins: "
                + ", ".join(
                    f"{g['workspace_id']}:{g['plugin_id']}:{g['key']}" for g in gaps
                ),
                code="plugin_credentials_in_use",
            )
        self.credentials.delete(credential_id)
        logger.info("Credential deleted: %s", credential_id)

    # -- Resolution ---------------------------------------------------------

    def resolve_credentials(
        self,
        credential_ids: list[uuid.UUID],
        *,
        org_id: uuid.UUID,
        user,
    ) -> ResolvedCredentials:
        """Resolve a list of credential IDs into env vars and SSH keys.

        Decrypts each credential and categorises it by type:
        - env credentials become {env_var_name: plaintext} entries.
        - file credentials become target-path/content pairs.
        - ssh_key credentials become decrypted private keys in a list.

        Resolves credentials that are visible to the user in the org
        (personal credentials owned by the user OR org credentials).

        Raises NotFoundError if any credential is not found or not visible.
        """
        if not credential_ids:
            return ResolvedCredentials()

        if self.credentials.get_many_internal_provider_secrets(credential_ids):
            raise NotFoundError(
                "Credential", ", ".join(str(value) for value in credential_ids)
            )

        credentials = self.credentials.get_many_by_ids(
            credential_ids,
            org_id=org_id,
            user_id=user.id,
        )

        found_ids = {c.id for c in credentials}
        missing = set(credential_ids) - found_ids
        if missing:
            raise NotFoundError(
                "Credential",
                ", ".join(str(m) for m in missing),
            )

        return self._resolve(credentials, user=user, org_id=org_id)

    def resolve_workspace_credentials(self, workspace) -> ResolvedCredentials:
        """Resolve ordinary credentials; reject any internal account attachment."""
        credentials = self.list_workspace_credentials(
            workspace.id, include_internal=True
        )
        if any(
            credential.service.credential_type == CredentialType.PROVIDER_SECRET
            for credential in credentials
        ):
            raise ConflictError(
                "Internal provider secrets cannot be attached to workspaces"
            )
        if not credentials:
            return ResolvedCredentials()
        return self._resolve(
            credentials,
            user=workspace.created_by,
            org_id=workspace.runner.organization_id,
        )

    def _resolve(self, credentials: list, *, user, org_id) -> ResolvedCredentials:
        """Check owners, OAuth bindings and uniqueness, then decrypt the values."""
        self._validate_credential_ownership(credentials, user=user, org_id=org_id)
        self._validate_oauth_bindings(credentials, user=user, org_id=org_id)
        self.assert_unique_workspace_credentials(credentials)
        return self._build_resolved_credentials(credentials)

    def _validate_credential_ownership(self, credentials, *, user, org_id) -> None:
        """Fail closed on every credential owner and organization boundary."""
        if org_id is None or user is None:
            raise ConflictError("Workspace owner and organization are required")
        for credential in credentials:
            if credential.service.organization_id not in {None, org_id}:
                raise NotFoundError("Credential", str(credential.id))
            if credential.service.owner_id not in {None, user.id}:
                raise NotFoundError("Credential", str(credential.id))
            if credential.user_id is not None:
                if (
                    credential.user_id != user.id
                    or credential.organization_id is not None
                ):
                    raise NotFoundError("Credential", str(credential.id))
            elif credential.organization_id != org_id:
                raise NotFoundError("Credential", str(credential.id))

    def _validate_oauth_bindings(self, credentials, *, user, org_id) -> None:
        """Validate OAuth ownership and grant integrity without plugin lookups."""
        if org_id is None or user is None:
            raise ConflictError("Workspace owner and organization are required")
        for credential in credentials:
            if credential.service.credential_type != CredentialType.MCP_OAUTH:
                continue
            if (
                not credential.oauth_server_url
                or not credential.oauth_resource
                or not credential.oauth_registration_id
                or credential.oauth_server_url != credential.service.oauth_server_url
            ):
                raise ConflictError("MCP OAuth credential binding is invalid")
            if credential.oauth_status not in {
                "connected",
                "reconnect_required",
                "disconnected",
            }:
                raise ConflictError("MCP OAuth credential status is invalid")
            if credential.service.organization_id not in {None, org_id}:
                raise NotFoundError("Credential", str(credential.id))
            if credential.user_id is not None and credential.user_id != user.id:
                raise NotFoundError("Credential", str(credential.id))
            if (
                credential.organization_id is not None
                and credential.organization_id != org_id
            ):
                raise NotFoundError("Credential", str(credential.id))
            status = oauth_credential_status(credential)
            if credential.oauth_status == "connected" and not status["connected"]:
                raise ConflictError("MCP OAuth credential requires reconnect")

    def _build_resolved_credentials(self, credentials: list) -> ResolvedCredentials:
        """Convert credential model instances into decrypted workspace values."""
        result = ResolvedCredentials(credentials=list(credentials))

        for cred in credentials:
            svc = cred.service
            if svc.credential_type == CredentialType.MCP_OAUTH:
                result.oauth_credentials.append(cred.id)
                continue
            plaintext = decrypt_value(cred.encrypted_value)
            if svc.credential_type == CredentialType.SSH_KEY:
                result.ssh_keys.append(plaintext)
            elif svc.credential_type == CredentialType.FILE and svc.target_path:
                result.files.append(
                    ResolvedCredentialFile(
                        target_path=svc.target_path,
                        content=plaintext,
                    )
                )
            elif svc.credential_type == CredentialType.ENV and svc.env_var_name:
                result.env_vars[svc.env_var_name] = plaintext

        return result

    # -- Internal helpers ---------------------------------------------------

    def assert_unique_workspace_credentials(self, credentials: list) -> None:
        """Reject attaching multiple credentials from the same service."""
        seen_service_ids: set[uuid.UUID] = set()

        for credential in credentials:
            if credential.service_id in seen_service_ids:
                raise ConflictError(
                    "Only one credential per credential service can be attached "
                    f"to a workspace. Conflicting service: {credential.service.name}."
                )
            seen_service_ids.add(credential.service_id)

    @staticmethod
    def _assert_service_active(service, org_id: uuid.UUID | None) -> None:
        """Require visible org services to be activated before new credentials.

        Personal services are always active for their owner.
        """
        if org_id is None or service.owner_id is not None:
            return
        active_ids = OrgCredentialServiceActivationRepository.activated_service_ids(
            org_id
        )
        if service.id not in active_ids:
            raise ValueError("Credential service is inactive for this organization")

    def _get_service_or_raise(self, service_id: uuid.UUID, *, org_id=None, user=None):
        if org_id is not None:
            service = self.service_repo.get_visible_by_id(
                service_id, org_id, getattr(user, "id", None)
            )
        else:
            service = self.service_repo.get_by_id(service_id)
        if service is None:
            raise NotFoundError("CredentialService", str(service_id))
        return service

    def _encrypt_for_service(self, service, value: str | None) -> tuple[str, str]:
        """Return (encrypted_value, public_key) for the given service type."""
        if service.credential_type == CredentialType.SSH_KEY:
            private_pem, public_openssh = generate_ssh_keypair()
            return encrypt_value(private_pem), public_openssh
        if not value:
            raise ValueError("A value is required for non-SSH credentials.")
        return encrypt_value(value), ""

    def _is_visible(self, credential, *, user, org_id: uuid.UUID) -> bool:
        """Return True if the credential is visible to the user in this org."""
        if credential.service.organization_id not in {None, org_id}:
            return False
        if credential.service.owner_id not in {None, user.id}:
            return False
        if credential.user_id is not None:
            return credential.user_id == user.id and credential.organization_id is None
        return credential.organization_id == org_id

    def _assert_can_edit(
        self, credential, *, user, org_id: uuid.UUID, is_admin: bool
    ) -> None:
        """Raise AuthenticationError if the user cannot edit this credential."""
        if credential.user_id is not None:
            # Personal credential — only the owner may edit
            if credential.user_id != user.id:
                raise AuthenticationError("You do not own this credential")
        else:
            # Org credential — must be admin of the owning org
            if credential.organization_id != org_id:
                raise NotFoundError("Credential", str(credential.id))
            if not is_admin:
                raise AuthenticationError(
                    "Only org admins can edit organization credentials"
                )
