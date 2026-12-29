"""Windows licensing administration: policy, product keys and user licenses.

License models (``WindowsLicensePolicy.mode``):

- ``per_device``: a Windows workspace holds one seat of one product key for
  its whole life (oldest key with a free seat first). The seat is freed only
  when the workspace deletion is confirmed, because the key stays installed
  in the guest until the VM is gone.
- ``per_user``: the workspace owner must hold a user license; the guest
  activates against KMS.
- ``unlicensed``: Windows runs without a product key or activation.

Boot admission and activation delivery live in :mod:`.admission`.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TypedDict

import structlog

from apps.accounts.models import User
from apps.licensing.models import (
    WindowsLicenseMode,
)
from apps.licensing.repositories import (
    PolicyValues,
    ProductKeyValues,
    WindowsLicensePolicyRepository,
    WindowsProductKeyRepository,
    WindowsUserLicenseRepository,
    WindowsWorkspaceLicenseRepository,
)
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import ConflictError, NotFoundError, ServiceError
from common.user_labels import owner_label
from common.utils import encrypt_value, hash_token

logger = structlog.get_logger(__name__)

_PRODUCT_KEY = re.compile(r"[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}")
_HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)")
MAX_SEATS = 100_000
MAX_LABEL_LENGTH = 255


class LicensingValidationError(ServiceError):
    """Invalid licensing input; adapters answer it with HTTP 400."""

    def __init__(self, message: str, code: str = "validation_error") -> None:
        super().__init__(message=message, code=code)


def normalize_product_key(value: str) -> str:
    """Return ``XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`` in upper case or raise."""
    key = re.sub(r"\s+", "", value or "").upper()
    if not _PRODUCT_KEY.fullmatch(key):
        raise LicensingValidationError(
            "Enter a product key as five groups of five letters or digits "
            "separated by hyphens.",
            code="windows_key_invalid",
        )
    return key


def normalize_kms_host(value: str | None) -> str:
    """Return a validated ``host``/``host:port`` (IPv6 as ``[addr]:port``)."""
    host = (value or "").strip()
    if not host:
        return ""
    port = None
    if host.startswith("["):
        address, closing, rest = host[1:].partition("]")
        if not closing:
            raise _invalid_kms_host()
        if rest:
            if not rest.startswith(":"):
                raise _invalid_kms_host()
            port = rest[1:]
        try:
            ipaddress.IPv6Address(address)
        except ValueError as exc:
            raise _invalid_kms_host() from exc
    else:
        name, separator, port_text = host.partition(":")
        if separator:
            port = port_text
        labels = name.rstrip(".").split(".")
        if len(name) > 253 or not all(_HOST_LABEL.fullmatch(p) for p in labels):
            raise _invalid_kms_host()
    if port is not None and not (port.isdigit() and 1 <= int(port) <= 65535):
        raise _invalid_kms_host()
    return host


def _invalid_kms_host() -> LicensingValidationError:
    return LicensingValidationError(
        "Enter the KMS host as a host name or IP address, optionally with :port."
    )


class PolicyChanges(TypedDict, total=False):
    """A partial policy update as sent by an admin.

    ``None`` leaves ``mode`` and ``user_license_seats`` unchanged; a present
    ``kms_host: None`` clears the host and ``max_running: None`` the cap.
    """

    mode: str | None
    kms_host: str | None
    user_license_seats: int | None
    max_running: int | None


class KeyChanges(TypedDict, total=False):
    """A label/seat change of a product key; ``None`` leaves a field unchanged."""

    label: str | None
    seats: int | None


class LicenseMember(TypedDict):
    """A member (or former member holding a license) in the admin view."""

    user_id: str
    label: str
    licensed: bool


@dataclass(frozen=True)
class WindowsProductKeyView:
    """A product key as admins see it (never the key itself)."""

    id: uuid.UUID
    label: str
    key_suffix: str
    seats: int
    used_seats: int
    created_at: datetime
    assignments: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


@dataclass(frozen=True)
class WindowsLicensingView:
    """The organization's Windows licensing state for its admins."""

    mode: str
    kms_host: str
    user_license_seats: int
    max_running: int | None
    product_keys: list[WindowsProductKeyView]
    members: list[LicenseMember]
    usage: dict[str, int]


class WindowsLicenseService:
    """Let organization admins edit Windows license policy, keys and users."""

    def __init__(self) -> None:
        self.policies = WindowsLicensePolicyRepository
        self.keys = WindowsProductKeyRepository
        self.users = WindowsUserLicenseRepository
        self.workspaces = WindowsWorkspaceLicenseRepository
        self.organizations = OrganizationService()

    def licensing(self, *, org_id: uuid.UUID, user: User) -> WindowsLicensingView:
        """Return the organization's licensing state (admins only)."""
        self.organizations.require_admin(user, org_id)
        return self._view(org_id)

    def update_policy(
        self, *, org_id: uuid.UUID, user: User, changes: PolicyChanges
    ) -> WindowsLicensingView:
        """Change mode, KMS host, user seats or running cap (admins only).

        Changing the mode never touches licenses workspaces already hold.
        """
        self.organizations.require_admin(user, org_id)
        values = self._policy_values(changes)
        with self.policies.locked(org_id) as policy:
            seats = values.get("user_license_seats")
            if seats is not None:
                granted = self.users.count(org_id)
                if seats < granted:
                    raise ConflictError(
                        f"{granted} members hold a Windows license. Revoke "
                        "licenses before reducing the seats below that.",
                        code="windows_user_seats_in_use",
                    )
            if values:
                self.policies.update(policy, **values)
        logger.info(
            "windows_license_policy_updated",
            organization_id=str(org_id),
            fields=sorted(values),
        )
        return self._view(org_id)

    def add_key(
        self,
        *,
        org_id: uuid.UUID,
        user: User,
        product_key: str,
        label: str = "",
        seats: int = 1,
    ) -> WindowsProductKeyView:
        """Add a product key to the pool (admins only)."""
        self.organizations.require_admin(user, org_id)
        key = normalize_product_key(product_key)
        label = self._label(label)
        seats = self._seats(seats)
        fingerprint = hash_token(key)
        with self.policies.locked(org_id):
            if self.keys.fingerprint_exists(org_id, fingerprint):
                raise ConflictError(
                    "This product key is already in the pool.",
                    code="windows_key_duplicate",
                )
            created = self.keys.create(
                organization_id=org_id,
                label=label,
                encrypted_key=encrypt_value(key),
                key_suffix=key[-5:],
                fingerprint=fingerprint,
                seats=seats,
                created_by=user,
            )
        logger.info(
            "windows_product_key_added",
            organization_id=str(org_id),
            product_key_id=str(created.id),
            seats=seats,
        )
        return self._key_view(org_id, created.id)

    def update_key(
        self,
        *,
        org_id: uuid.UUID,
        user: User,
        key_id: uuid.UUID,
        changes: KeyChanges,
    ) -> WindowsProductKeyView:
        """Change a key's label or seats (admins only)."""
        self.organizations.require_admin(user, org_id)
        values: ProductKeyValues = {}
        label = changes.get("label")
        if label is not None:
            values["label"] = self._label(label)
        seats = changes.get("seats")
        if seats is not None:
            values["seats"] = self._seats(seats)
        with self.policies.locked(org_id):
            key = self.keys.get_for_org(key_id, org_id, lock=True)
            if key is None:
                raise NotFoundError("Product key")
            if "seats" in values:
                used = self.keys.used_seats(key.id)
                if values["seats"] < used:
                    raise ConflictError(
                        f"{_workspaces_use(used)} this key, so it needs at least "
                        f"{used} seats.",
                        code="windows_key_seats_in_use",
                    )
            self.keys.update(key, **values)
        return self._key_view(org_id, key_id)

    def delete_key(self, *, org_id: uuid.UUID, user: User, key_id: uuid.UUID) -> None:
        """Delete a key without assigned seats (admins only)."""
        self.organizations.require_admin(user, org_id)
        with self.policies.locked(org_id):
            key = self.keys.get_for_org(key_id, org_id, lock=True)
            if key is None:
                raise NotFoundError("Product key")
            used = self.keys.used_seats(key.id)
            if used:
                raise ConflictError(
                    f"{_workspaces_use(used)} this key. "
                    "It can be removed once they are deleted.",
                    code="windows_key_in_use",
                )
            self.keys.delete(key)
        logger.info(
            "windows_product_key_deleted",
            organization_id=str(org_id),
            product_key_id=str(key_id),
        )

    def grant_user(
        self, *, org_id: uuid.UUID, user: User, user_id: int
    ) -> WindowsLicensingView:
        """License an active member for Windows (admins only)."""
        self.organizations.require_admin(user, org_id)
        if self.organizations.get_active_membership(user_id, org_id) is None:
            raise NotFoundError("Member")
        with self.policies.locked(org_id) as policy:
            if not self.users.has(org_id, user_id):
                if self.users.count(org_id) >= policy.user_license_seats:
                    raise ConflictError(
                        "All Windows user licenses are assigned.",
                        code="windows_user_seats_exhausted",
                    )
                self.users.grant(org_id, user_id, created_by=user)
        return self._view(org_id)

    def revoke_user(
        self, *, org_id: uuid.UUID, user: User, user_id: int
    ) -> WindowsLicensingView:
        """Revoke a user license (admins only).

        Running workspaces keep running; their next start is refused.
        """
        self.organizations.require_admin(user, org_id)
        with self.policies.locked(org_id):
            self.users.revoke(org_id, user_id)
        return self._view(org_id)

    # -- Views and validation --------------------------------------------------

    def _view(self, org_id: uuid.UUID) -> WindowsLicensingView:
        """Compose the admin view: owner labels only, never workspace names."""
        policy = self.policies.current(org_id)
        licensed = {user.pk: user for user in self.users.licensed_users(org_id)}
        people = {
            membership.user.pk: membership.user
            for membership in self.organizations.list_active_members(org_id)
        }
        # License holders who left stay listed so admins can revoke them.
        people.update(licensed)
        members = sorted(
            (
                LicenseMember(
                    user_id=str(person.pk),
                    label=owner_label(person),
                    licensed=person.pk in licensed,
                )
                for person in people.values()
            ),
            key=lambda member: (member["label"].lower(), member["user_id"]),
        )
        return WindowsLicensingView(
            mode=policy.mode,
            kms_host=policy.kms_host,
            user_license_seats=policy.user_license_seats,
            max_running=policy.max_running,
            product_keys=self._key_views(org_id),
            members=members,
            usage=self.workspaces.usage(org_id),
        )

    def _key_views(self, org_id: uuid.UUID) -> list[WindowsProductKeyView]:
        assignments: dict[uuid.UUID, list[dict[str, str]]] = {}
        for row in self.workspaces.assignments(org_id):
            if row.product_key_id is None:  # assignments() holds key seats only
                continue
            assignments.setdefault(row.product_key_id, []).append(
                {
                    "owner_label": owner_label(row.workspace.created_by),
                    "activation_status": row.activation_status,
                }
            )
        return [
            WindowsProductKeyView(
                id=key.id,
                label=key.label,
                key_suffix=key.key_suffix,
                seats=key.seats,
                used_seats=used_seats,
                created_at=key.created_at,
                assignments=assignments.get(key.id, []),
            )
            for key, used_seats in self.keys.list_for_org(org_id)
        ]

    def _key_view(self, org_id: uuid.UUID, key_id: uuid.UUID) -> WindowsProductKeyView:
        return next(view for view in self._key_views(org_id) if view.id == key_id)

    @staticmethod
    def _policy_values(changes: PolicyChanges) -> PolicyValues:
        """Validate a partial policy update; ``max_running=None`` clears the cap."""
        values: PolicyValues = {}
        mode = changes.get("mode")
        if mode is not None:
            if mode not in WindowsLicenseMode.values:
                raise LicensingValidationError(
                    "mode must be one of: " + ", ".join(WindowsLicenseMode.values)
                )
            values["mode"] = mode
        if "kms_host" in changes:
            values["kms_host"] = normalize_kms_host(changes["kms_host"])
        seats = changes.get("user_license_seats")
        if seats is not None:
            if not 0 <= seats <= MAX_SEATS:
                raise LicensingValidationError(
                    f"user_license_seats must be between 0 and {MAX_SEATS}"
                )
            values["user_license_seats"] = seats
        if "max_running" in changes:
            cap = changes["max_running"]
            if cap is not None and not 0 <= cap <= MAX_SEATS:
                raise LicensingValidationError(
                    f"max_running must be between 0 and {MAX_SEATS}"
                )
            values["max_running"] = cap
        return values

    @staticmethod
    def _label(label: str | None) -> str:
        value = (label or "").strip()
        if len(value) > MAX_LABEL_LENGTH:
            raise LicensingValidationError(
                f"label must be at most {MAX_LABEL_LENGTH} characters"
            )
        return value

    @staticmethod
    def _seats(seats: int) -> int:
        if not 1 <= seats <= MAX_SEATS:
            raise LicensingValidationError(f"seats must be between 1 and {MAX_SEATS}")
        return seats


def _workspaces_use(count: int) -> str:
    """``1 workspace uses`` / ``2 workspaces use``."""
    return f"{count} workspace uses" if count == 1 else f"{count} workspaces use"
