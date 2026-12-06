"""Expo apps that workspace agents publish to their user's mobile app.

An app is identified by its Expo ``slug`` per owner and organization; every
publish adds an immutable version. Version files are content-addressed blobs,
so unchanged bundles and assets are stored once across versions and apps.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Protocol

from django.conf import settings
from django.db import models
from pydantic import JsonValue

from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from apps.accounts.models import User
    from apps.organizations.models import Organization


class PublishingWorkspace(Protocol):
    """The columns of the ``runners.Workspace`` an app was published from.

    Runner models stay inside the runners app, so apps type the relation by
    what they read.
    """

    @property
    def id(self) -> uuid.UUID:
        """Return the workspace id."""
        ...

    @property
    def name(self) -> str:
        """Return the owner-private workspace name."""
        ...


def blob_upload_to(instance: AppBlob, _filename: str) -> str:
    """Store blobs by content hash, fanned out over 256 directories."""
    return f"apps/blobs/{instance.sha256[:2]}/{instance.sha256}"


class AppBlob(models.Model):
    """One immutable file (JS bundle, asset or icon) keyed by its SHA-256."""

    sha256: models.CharField[str, str] = models.CharField(
        primary_key=True, max_length=64
    )
    md5: models.CharField[str, str] = models.CharField(max_length=32)
    size: models.PositiveBigIntegerField[int, int] = models.PositiveBigIntegerField()
    file = models.FileField(upload_to=blob_upload_to, max_length=255)
    created_at = creation_timestamp()

    class Meta:
        db_table = "mobile_apps_blob"

    def __str__(self) -> str:
        return self.sha256


class App(models.Model):
    """An Expo app published to one user, identified by its Expo slug."""

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE
    )
    organization_id: uuid.UUID
    owner: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    owner_id: int
    # The workspace that last published the app; kept when it is deleted.
    workspace: models.ForeignKey[PublishingWorkspace | None] = models.ForeignKey(
        "runners.Workspace", null=True, blank=True, on_delete=models.SET_NULL
    )
    workspace_id: uuid.UUID | None
    slug: models.CharField[str, str] = models.CharField(max_length=255)
    name: models.CharField[str, str] = models.CharField(max_length=255)
    # Expo project directory in the workspace, so later chats find the source.
    project_path: models.CharField[str, str] = models.CharField(
        max_length=1024, blank=True, default=""
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()
    if TYPE_CHECKING:
        versions: RelatedManager[AppVersion]

    class Meta:
        db_table = "mobile_apps_app"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "owner", "slug"],
                name="mobile_apps_unique_owner_slug",
            )
        ]

    def __str__(self) -> str:
        return self.slug


class AppVersion(models.Model):
    """One immutable published build of an app."""

    id = uuid_primary_key()
    app: models.ForeignKey[App] = models.ForeignKey(
        App, on_delete=models.CASCADE, related_name="versions"
    )
    app_id: uuid.UUID
    # Sequential per app, starting at 1; the newest version is the one offered.
    number: models.PositiveIntegerField[int, int] = models.PositiveIntegerField()
    # The Expo config ``version`` (e.g. "1.2.0"), shown to the user.
    version_name: models.CharField[str, str] = models.CharField(max_length=64)
    sdk_version: models.CharField[str, str] = models.CharField(max_length=32)
    notes: models.TextField[str, str] = models.TextField(blank=True, default="")
    # Public Expo config (``expo config --type public``) the app reads as
    # ``Constants.expoConfig``.
    expo_config: models.JSONField[dict[str, JsonValue], dict[str, JsonValue]] = (
        models.JSONField(default=dict)
    )
    icon: models.ForeignKey[AppBlob | None] = models.ForeignKey(
        AppBlob,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    icon_id: str | None
    created_at = creation_timestamp()
    if TYPE_CHECKING:
        files: RelatedManager[AppFile]

    class Meta:
        db_table = "mobile_apps_version"
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(
                fields=["app", "number"], name="mobile_apps_unique_version_number"
            )
        ]

    def __str__(self) -> str:
        return f"{self.version_name} (#{self.number})"


class AppFile(models.Model):
    """A file of a version on one platform: its launch bundle or an asset."""

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"

    class Kind(models.TextChoices):
        BUNDLE = "bundle", "Bundle"
        ASSET = "asset", "Asset"

    version: models.ForeignKey[AppVersion] = models.ForeignKey(
        AppVersion, on_delete=models.CASCADE, related_name="files"
    )
    version_id: uuid.UUID
    platform: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Platform.choices
    )
    kind: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Kind.choices
    )
    # Metro asset hash the bundle references (empty for the bundle itself).
    key: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    extension: models.CharField[str, str] = models.CharField(
        max_length=16, blank=True, default=""
    )
    blob: models.ForeignKey[AppBlob] = models.ForeignKey(
        AppBlob, on_delete=models.PROTECT, related_name="+"
    )
    blob_id: str

    class Meta:
        db_table = "mobile_apps_file"
        constraints = [
            models.UniqueConstraint(
                fields=["version", "platform", "kind", "key"],
                name="mobile_apps_unique_version_file",
            )
        ]
        indexes = [
            models.Index(fields=["version", "platform"], name="mobile_apps_file_vp_idx")
        ]

    def __str__(self) -> str:
        return f"{self.platform} {self.kind} {self.key}".rstrip()
