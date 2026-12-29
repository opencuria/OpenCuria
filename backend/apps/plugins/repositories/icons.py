"""Persistence of plugin icons (content-addressed blobs)."""

from __future__ import annotations

from apps.plugins.models import PluginIcon


class PluginIconRepository:
    """Data access for PluginIcon records."""

    @staticmethod
    def store(*, sha256: str, content_type: str, data: bytes) -> PluginIcon:
        """Return the icon with this hash, creating it on first sight."""
        icon, _ = PluginIcon.objects.get_or_create(
            sha256=sha256, defaults={"content_type": content_type, "data": data}
        )
        return icon

    @staticmethod
    def get(sha256: str) -> PluginIcon | None:
        """Fetch an icon by its content hash."""
        return PluginIcon.objects.filter(sha256=sha256).first()
