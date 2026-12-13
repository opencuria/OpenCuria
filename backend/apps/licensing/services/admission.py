"""Windows license admission at boot, release, activation delivery and state.

Admission runs whenever a Windows workspace boots (create, clone, start and
start retries). A workspace holding a key seat may always boot; otherwise the
current mode decides, so a mode change applies at the next boot and never
revokes held seats. Resets, updates and capture replacements keep the
workspace's license. The optional running cap applies in every mode. Linux
workspaces are never affected. Admission must run inside the caller's
lifecycle transaction, after the runner lock; it writes only after every
check passed.
"""

from __future__ import annotations

import uuid
from typing import Protocol

import structlog
from cryptography.fernet import InvalidToken
from django.utils import timezone
from pydantic import JsonValue

from apps.licensing.models import (
    WindowsActivationStatus,
    WindowsLicenseKind,
    WindowsLicenseMode,
    WindowsLicensePolicy,
    WindowsWorkspaceLicense,
)
from apps.licensing.repositories import (
    WindowsLicensePolicyRepository,
    WindowsProductKeyRepository,
    WindowsUserLicenseRepository,
    WindowsWorkspaceLicenseRepository,
)
from common.exceptions import ConflictError
from common.guest_os import WINDOWS, normalize_guest_os
from common.utils import decrypt_value
from common.workspace_lifecycle import WorkspaceStatus

logger = structlog.get_logger(__name__)

REPORTED_STATUSES = {
    WindowsActivationStatus.ACTIVATED,
    WindowsActivationStatus.FAILED,
    WindowsActivationStatus.NOT_ACTIVATED,
}


class LicensedRunner(Protocol):
    """The runner of a licensed workspace: only its organization matters."""

    @property
    def organization_id(self) -> uuid.UUID:
        """The organization that owns the runner."""
        ...


class LicensedWorkspace(Protocol):
    """What admission reads of a runners ``Workspace``.

    Licensing sits below the runners app and never imports its models.
    """

    @property
    def id(self) -> uuid.UUID:
        """The workspace id (the license row's key)."""
        ...

    @property
    def runner(self) -> LicensedRunner:
        """The runner the workspace runs on."""
        ...

    @property
    def created_by_id(self) -> int | None:
        """The owner, whose user license the per-user mode checks."""
        ...

    @property
    def status(self) -> str:
        """The lifecycle status (``WorkspaceStatus``)."""
        ...


def is_windows(workspace: object) -> bool:
    """Whether the workspace runs a Windows guest.

    ``Workspace.guest_os`` reads the base image, which may be missing; such a
    workspace is not Windows.
    """
    return normalize_guest_os(getattr(workspace, "guest_os", None)) == WINDOWS


class WindowsLicenseAdmission:
    """Admit Windows boots, free seats and deliver activation input."""

    def __init__(self) -> None:
        self.policies = WindowsLicensePolicyRepository
        self.keys = WindowsProductKeyRepository
        self.users = WindowsUserLicenseRepository
        self.workspaces = WindowsWorkspaceLicenseRepository

    def admit(self, workspace: LicensedWorkspace) -> None:
        """Admit a Windows workspace to boot and store the license it boots with.

        Covers create, clone, start and start retries. The caller holds the
        runner and workspace locks of an open transaction.
        """
        if not is_windows(workspace):
            return
        organization_id = workspace.runner.organization_id
        policy = self.policies.lock(organization_id)
        held = self.workspaces.get(workspace.id, lock=True)
        self._admit_locked(workspace, policy, held)

    def admit_recreate(self, workspace: LicensedWorkspace) -> None:
        """Admit a reset, update or capture replacement of the same workspace.

        The workspace identity stays, so it keeps its license row (an image
        line never changes its guest OS). Only a workspace that is not running
        now boots during the recreate and counts against the running cap. A
        Windows workspace without a row is admitted like a create.
        """
        if not is_windows(workspace):
            return
        organization_id = workspace.runner.organization_id
        policy = self.policies.lock(organization_id)
        held = self.workspaces.get(workspace.id, lock=True)
        if held is None:
            self._admit_locked(workspace, policy, held)
        elif workspace.status != WorkspaceStatus.RUNNING.value:
            self._check_running_cap(policy, organization_id, workspace.id)

    def _admit_locked(
        self,
        workspace: LicensedWorkspace,
        policy: WindowsLicensePolicy,
        held: WindowsWorkspaceLicense | None,
    ) -> None:
        """Decide and store the license of a boot under the policy lock."""
        organization_id = workspace.runner.organization_id
        kind, key_id = self._decide(
            policy,
            organization_id=organization_id,
            owner_id=workspace.created_by_id,
            held=held,
            lock=True,
        )
        self._check_running_cap(policy, organization_id, workspace.id)
        self.workspaces.assign(workspace.id, kind=kind, product_key_id=key_id)
        logger.info(
            "windows_license_admitted",
            workspace_id=str(workspace.id),
            organization_id=str(organization_id),
            kind=kind,
            product_key_id=str(key_id) if key_id else None,
        )

    def preflight(
        self,
        *,
        organization_id: uuid.UUID,
        guest_os: str | None,
        owner_id: int | None,
        workspace_id: uuid.UUID | None = None,
    ) -> None:
        """Reject an admission early, without locks or writes.

        Only :meth:`admit` inside the lifecycle transaction is authoritative.
        """
        if normalize_guest_os(guest_os) != WINDOWS:
            return
        policy = self.policies.current(organization_id)
        held = self.workspaces.get(workspace_id) if workspace_id else None
        self._decide(
            policy,
            organization_id=organization_id,
            owner_id=owner_id,
            held=held,
            lock=False,
        )
        self._check_running_cap(policy, organization_id, workspace_id)

    def preflight_workspace(self, workspace: LicensedWorkspace) -> None:
        """Reject starting an existing workspace early (see :meth:`preflight`)."""
        self.preflight(
            organization_id=workspace.runner.organization_id,
            guest_os=getattr(workspace, "guest_os", None),
            owner_id=workspace.created_by_id,
            workspace_id=workspace.id,
        )

    def preflight_recreate(self, workspace: LicensedWorkspace) -> None:
        """Reject a recreate early (see :meth:`admit_recreate`), without locks."""
        if not is_windows(workspace):
            return
        if self.workspaces.get(workspace.id) is None:
            self.preflight_workspace(workspace)
        elif workspace.status != WorkspaceStatus.RUNNING.value:
            organization_id = workspace.runner.organization_id
            self._check_running_cap(
                self.policies.current(organization_id), organization_id, workspace.id
            )

    def _decide(
        self,
        policy: WindowsLicensePolicy,
        *,
        organization_id: uuid.UUID,
        owner_id: int | None,
        held: WindowsWorkspaceLicense | None,
        lock: bool,
    ) -> tuple[str, uuid.UUID | None]:
        """Return the license kind and key a workspace boots with, or raise."""
        if held is not None and held.kind == WindowsLicenseKind.DEVICE_KEY.value:
            return WindowsLicenseKind.DEVICE_KEY, held.product_key_id
        if policy.mode == WindowsLicenseMode.PER_DEVICE.value:
            key = self.keys.first_with_free_seat(organization_id, lock=lock)
            if key is None:
                raise ConflictError(
                    "All Windows licenses of this organization are in use.",
                    code="windows_license_unavailable",
                )
            return WindowsLicenseKind.DEVICE_KEY, key.id
        if policy.mode == WindowsLicenseMode.PER_USER.value:
            if owner_id is None or not self.users.has(organization_id, owner_id):
                raise ConflictError(
                    "Your account has no Windows license in this organization.",
                    code="windows_user_not_licensed",
                )
            return WindowsLicenseKind.USER, None
        return WindowsLicenseKind.UNLICENSED, None

    def _check_running_cap(
        self,
        policy: WindowsLicensePolicy,
        organization_id: uuid.UUID,
        workspace_id: uuid.UUID | None,
    ) -> None:
        """Reject a boot that would exceed the organization's running cap."""
        if policy.max_running is None:
            return
        running = self.workspaces.count_running(
            organization_id, exclude_workspace_id=workspace_id
        )
        if running + 1 > policy.max_running:
            raise ConflictError(
                "The maximum number of running Windows workspaces is reached.",
                code="windows_running_limit",
            )

    # -- Release ---------------------------------------------------------------

    def release_deleted(self) -> int:
        """Free licenses of workspaces already deleted (idempotent safety net)."""
        released = self.workspaces.release_deleted()
        if released:
            logger.info("windows_licenses_released", count=released)
        return released

    # -- Activation ------------------------------------------------------------

    def activation_payload(self, workspace: LicensedWorkspace) -> dict[str, str] | None:
        """Return the secret activation input of a delivery; None for Linux.

        The product key is decrypted here and must never be persisted or
        logged by callers.
        """
        if not is_windows(workspace):
            return None
        row = self.workspaces.get(workspace.id)
        if row is None or row.kind == WindowsLicenseKind.UNLICENSED.value:
            return {"mode": "none"}
        if row.kind == WindowsLicenseKind.USER.value:
            policy = self.policies.current(workspace.runner.organization_id)
            return {"mode": "kms", "kms_host": policy.kms_host}
        product_key = _readable_key(row)
        if product_key is None:
            # A broken key must not block the lifecycle; the guest stays
            # unactivated and admins see the failed activation.
            logger.error(
                "windows_product_key_unreadable",
                workspace_id=str(workspace.id),
                product_key_id=str(row.product_key_id),
            )
            return {"mode": "none"}
        return {"mode": "key", "product_key": product_key}

    def record_activation(self, workspace_id: uuid.UUID, result: JsonValue) -> None:
        """Store an activation result reported by the runner; ignore bad input."""
        if not isinstance(result, dict):
            return
        status = result.get("status")
        if not isinstance(status, str) or status not in REPORTED_STATUSES:
            logger.warning(
                "windows_activation_status_ignored",
                workspace_id=str(workspace_id),
                status=str(status)[:32],
            )
            return
        code = result.get("code")
        code = code.strip()[:32] if isinstance(code, str) else ""
        self.workspaces.record_activation(
            workspace_id, status=status, code=code, checked_at=timezone.now()
        )

    # -- Workspace state -------------------------------------------------------

    def workspace_states_many(
        self, workspace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, dict[str, str]]:
        """Return the license state shown to workspace owners, per workspace."""
        return {
            workspace_id: {
                "kind": row.kind,
                "activation_status": row.activation_status,
                "activation_code": row.activation_code,
            }
            for workspace_id, row in self.workspaces.states_many(workspace_ids).items()
        }


def _readable_key(row: WindowsWorkspaceLicense) -> str | None:
    """Decrypt the row's product key; None when it is missing or unreadable."""
    if row.product_key is None:
        return None
    try:
        return decrypt_value(row.product_key.encrypted_key)
    except (InvalidToken, ValueError, TypeError):
        # Wrong or rotated encryption key, or a corrupted ciphertext.
        return None
