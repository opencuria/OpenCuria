"""Business logic for apps that workspace agents publish to their user."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from asgiref.sync import sync_to_async

from apps.gateway.services.ports import ProcessRunners, process_view
from apps.mobile_apps.models import App, AppBlob, AppFile, AppVersion
from apps.mobile_apps.repositories import AppRepository, NewVersion, VersionFile
from apps.mobile_apps.runtime import app_runtime
from apps.mobile_apps.services.export import (
    MAX_NOTES_CHARS,
    AppExport,
    Platform,
    is_platform,
    package_dependencies,
    parse_export,
)
from apps.mobile_apps.services.ports import ExportSource
from apps.mobile_apps.services.sources import WorkspaceExportReader
from apps.runners.enums import ProcessKind
from apps.runners.services.composition import get_runner_service
from common.exceptions import NotFoundError

#: Published versions kept per app; older ones and their unshared files go.
VERSION_RETENTION = 5


@dataclass(frozen=True)
class PublishResult:
    """A stored version and what the agent should know about it."""

    version: AppVersion
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class AppListing:
    """An app with versions (newest first) and their download sizes."""

    app: App
    versions: list[AppVersion]
    #: Per version: platform -> total bytes of its bundle and assets.
    sizes: dict[uuid.UUID, dict[str, int]]

    @property
    def latest(self) -> AppVersion | None:
        """The version devices are offered."""
        return self.versions[0] if self.versions else None

    def platforms(self, version: AppVersion) -> dict[str, int]:
        """Download size per platform *version* supports."""
        return self.sizes.get(version.id, {})


@dataclass(frozen=True)
class ManifestFile:
    """A downloadable file of a version."""

    sha256: str
    md5: str
    size: int


@dataclass(frozen=True)
class ManifestAsset(ManifestFile):
    """An asset the bundle references by its Metro hash ``key``."""

    key: str
    extension: str


@dataclass(frozen=True)
class PublishRequest:
    """An exported Expo build in a workspace to publish to its owner."""

    owner_id: int
    organization_id: uuid.UUID
    workspace_id: uuid.UUID
    project_path: str
    output_dir: str = "dist"
    notes: str = ""


@dataclass(frozen=True)
class AppManifest:
    """Everything a device needs to install one version on one platform."""

    app: App
    version: AppVersion
    platform: Platform
    bundle: ManifestFile
    assets: list[ManifestAsset]


def _blob_file(blob: AppBlob) -> ManifestFile:
    return ManifestFile(sha256=blob.sha256, md5=blob.md5, size=blob.size)


class AppService:
    """Publishes, lists, serves and deletes a user's apps."""

    def __init__(
        self,
        repository: type[AppRepository] = AppRepository,
        reader: ExportSource | None = None,
        runners: Callable[[], ProcessRunners] = get_runner_service,
    ) -> None:
        self.apps = repository
        self.reader = reader or WorkspaceExportReader()
        self._runners = runners

    # -- Publishing -------------------------------------------------------

    async def publish(self, request: PublishRequest) -> PublishResult:
        """Read an exported Expo build from the workspace and add a version.

        The app is matched by its Expo slug for this owner; a new slug creates
        a new app.

        Raises:
            ExportError: When the build cannot run in the OpenCuria app.
            ServiceError: When the workspace or its runner is unavailable.
        """
        files, package_json = await self.reader.read(
            request.workspace_id, request.project_path, request.output_dir
        )
        export = await asyncio.to_thread(
            parse_export,
            files,
            app_runtime(),
            package_dependencies(package_json),
        )
        version = await sync_to_async(self._store)(export, request)
        backend_warnings = await self._backend_warnings(
            request.workspace_id, export.backends
        )
        return PublishResult(
            version=version, warnings=(*export.warnings, *backend_warnings)
        )

    async def _backend_warnings(
        self, workspace_id: uuid.UUID, labels: tuple[str, ...]
    ) -> list[str]:
        """Explain backends the app calls that its workspace cannot serve."""
        if not labels:
            return []
        records = await self._runners().process_manager.list_processes(
            workspace_id, live=False
        )
        kinds: dict[str, set[str]] = {}
        for process in map(process_view, records):
            kinds.setdefault((process.name or "").lower(), set()).add(process.kind)
        warnings: list[str] = []
        for label in labels:
            found = kinds.get(label, set())
            if ProcessKind.PERSISTENT in found:
                continue
            fix = f"process_start(name='{label}', for_user=true)"
            warnings.append(
                f"The app calls {label}.opencuria.local, but process '{label}' "
                f"stops when your run ends; restart it with {fix}."
                if found
                else f"The app calls {label}.opencuria.local, but this workspace "
                f"has no process named '{label}'; start the server with {fix}."
            )
        return warnings

    def _blob(self, content: bytes) -> AppBlob:
        return self.apps.ensure_blob(
            hashlib.sha256(content).hexdigest(),
            hashlib.md5(content, usedforsecurity=False).hexdigest(),
            content,
        )

    def _store(self, export: AppExport, request: PublishRequest) -> AppVersion:
        rows: list[VersionFile] = []
        for platform, build in export.platforms.items():
            rows.append(
                (platform, AppFile.Kind.BUNDLE, "", "", self._blob(build.bundle))
            )
            rows.extend(
                (
                    platform,
                    AppFile.Kind.ASSET,
                    asset.key,
                    asset.extension,
                    self._blob(asset.content),
                )
                for asset in build.assets
            )
        version = self.apps.create_version(
            NewVersion(
                organization_id=request.organization_id,
                owner_id=request.owner_id,
                workspace_id=request.workspace_id,
                slug=export.slug,
                name=export.name,
                project_path=request.project_path,
                version_name=export.version_name,
                sdk_version=export.sdk_version,
                notes=request.notes.strip()[:MAX_NOTES_CHARS],
                expo_config=export.config,
                icon=self._blob(export.icon) if export.icon else None,
                files=rows,
            )
        )
        if self.apps.delete_versions_beyond(version.app_id, VERSION_RETENTION):
            self.apps.delete_unreferenced_blobs()
        return version

    # -- Reading ----------------------------------------------------------

    def _listings(self, apps: list[App], *, latest_only: bool) -> list[AppListing]:
        versions = self.apps.versions_by_app(
            (app.id for app in apps), latest_only=latest_only
        )
        sizes = self.apps.version_platforms(
            version.id for rows in versions.values() for version in rows
        )
        return [
            AppListing(app=app, versions=versions.get(app.id, []), sizes=sizes)
            for app in apps
        ]

    def list_apps(
        self, *, organization_id: uuid.UUID, owner_id: int
    ) -> list[AppListing]:
        """Return the user's apps with their newest version, newest first."""
        apps = self.apps.list_owned(organization_id, owner_id)
        return self._listings(apps, latest_only=True)

    def get_app(
        self, app_id: uuid.UUID, *, organization_id: uuid.UUID, owner_id: int
    ) -> App:
        """One of the user's apps.

        Raises:
            NotFoundError: For unknown or foreign apps.
        """
        app = self.apps.get_owned(app_id, organization_id, owner_id)
        if app is None:
            raise NotFoundError("App", str(app_id))
        return app

    def app_detail(
        self, app_id: uuid.UUID, *, organization_id: uuid.UUID, owner_id: int
    ) -> AppListing:
        """One of the user's apps with all retained versions."""
        app = self.get_app(app_id, organization_id=organization_id, owner_id=owner_id)
        return self._listings([app], latest_only=False)[0]

    def version_sizes(self, version: AppVersion) -> dict[str, int]:
        """Download size per platform of one version."""
        return self.apps.version_platforms([version.id]).get(version.id, {})

    def _version(
        self,
        app_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
    ) -> tuple[App, AppVersion]:
        app = self.get_app(app_id, organization_id=organization_id, owner_id=owner_id)
        version = self.apps.get_version(app.id, version_id)
        if version is None:
            raise NotFoundError("App version", str(version_id))
        return app, version

    def manifest(
        self,
        app_id: uuid.UUID,
        version_id: uuid.UUID,
        platform: str,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
    ) -> AppManifest:
        """Return the files a device downloads to install a version.

        Raises:
            NotFoundError: For foreign apps or a platform the build lacks.
            ValueError: For an unknown platform.
        """
        if not is_platform(platform):
            raise ValueError(f"Unknown platform '{platform}'.")
        app, version = self._version(
            app_id, version_id, organization_id=organization_id, owner_id=owner_id
        )
        files = self.apps.version_files(version.id, platform)
        bundle = next((f for f in files if f.kind == AppFile.Kind.BUNDLE.value), None)
        if bundle is None:
            raise NotFoundError(f"{platform} build of version {version.number}")
        assets = [
            ManifestAsset(
                sha256=f.blob.sha256,
                md5=f.blob.md5,
                size=f.blob.size,
                key=f.key,
                extension=f.extension,
            )
            for f in files
            if f.kind == AppFile.Kind.ASSET.value
        ]
        return AppManifest(
            app=app,
            version=version,
            platform=platform,
            bundle=_blob_file(bundle.blob),
            assets=assets,
        )

    def open_file(
        self,
        app_id: uuid.UUID,
        version_id: uuid.UUID,
        sha256: str,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
    ) -> AppBlob:
        """Return a file of one of the user's versions (bundle, asset or icon)."""
        _app, version = self._version(
            app_id, version_id, organization_id=organization_id, owner_id=owner_id
        )
        blob = self.apps.blob_in_version(version.id, sha256)
        if blob is None:
            raise NotFoundError("App file")
        return blob

    # -- Removing ---------------------------------------------------------

    def delete_app(
        self, app_id: uuid.UUID, *, organization_id: uuid.UUID, owner_id: int
    ) -> None:
        """Delete an app with every version; installed copies keep working."""
        app = self.get_app(app_id, organization_id=organization_id, owner_id=owner_id)
        self.apps.delete_app(app)
        self.apps.delete_unreferenced_blobs()
