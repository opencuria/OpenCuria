"""Sync the catalog integrations from the MCP Registry into the lock file."""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import BaseCommand, CommandError
from typing_extensions import override

from apps.plugins.services.catalog_lock import CatalogLockError
from apps.plugins.services.catalog_sync import check_catalog, sync_catalog
from apps.plugins.services.registry import RegistryUnavailableError
from apps.plugins.services.registry_servers import RegistryEntryError
from apps.plugins.services.skill_imports import SkillImportError


class Command(BaseCommand):
    """Write ``bundled/catalog.lock.json`` and icons, or check them offline."""

    help = (
        "Fetch the allowlisted MCP Registry entries (pinned versions; servers "
        "the registry does not list are described by the allowlist), probe "
        "their sign-in, resolve their icons, vendor the allowlisted skill "
        "folders (pinned commits, license checked) and rewrite the catalog lock "
        "file. --check verifies the lock against the allowlist without network."
    )

    @override
    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--check",
            action="store_true",
            help="Fail when the lock file is out of date (no network).",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Sync, or with ``--check`` report what is out of date."""
        if options.get("check"):
            problems = check_catalog()
            if problems:
                raise CommandError(
                    "The catalog lock is out of date:\n- " + "\n- ".join(problems)
                )
            self.stdout.write("The catalog lock is up to date.")
            return
        try:
            result = sync_catalog()
        except (
            RegistryEntryError,
            RegistryUnavailableError,
            CatalogLockError,
            SkillImportError,
        ) as exc:
            raise CommandError(str(exc)) from None
        for name, entry in sorted(result.entries.items()):
            icon = entry.icon.source if entry.icon else "letter avatar"
            self.stdout.write(f"{name} {entry.version}: auth {entry.auth}, icon {icon}")
        for key, source in sorted(result.skills.items()):
            self.stdout.write(
                f"{key}: {len(source.folders)} skill(s), license {source.license}"
            )
