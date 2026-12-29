"""Bootstrap the first admin, organization and instance runner of a deployment."""

from __future__ import annotations

import os

from django.core.management.base import BaseCommand, CommandError, CommandParser
from typing_extensions import override

from apps.accounts.services.admins import admin_exists, ensure_admin
from apps.organizations.services.organizations import OrganizationService
from apps.runners.services.composition import get_runner_service


class Command(BaseCommand):
    """Create the minimum data a fresh deployment needs to be usable."""

    help = (
        "Ensure that an admin user, organization and (unless --no-runner) an "
        "instance runner serving every organization exist. install.sh passes "
        "secrets as OPENCURIA_* variables."
    )

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Declare the admin, organization and runner options."""
        parser.add_argument(
            "--admin-email", default="", help="Email address of the admin user."
        )
        parser.add_argument(
            "--admin-password",
            default=os.getenv("OPENCURIA_ADMIN_PASSWORD", ""),
            help="Password for a new admin (default: $OPENCURIA_ADMIN_PASSWORD).",
        )
        parser.add_argument(
            "--organization-name",
            default="Default",
            help="Name of the admin's organization.",
        )
        parser.add_argument(
            "--runner-name", default="local", help="Name of the runner record."
        )
        parser.add_argument(
            "--runner-token",
            default=os.getenv("OPENCURIA_RUNNER_TOKEN", ""),
            help="Plaintext runner token (default: $OPENCURIA_RUNNER_TOKEN).",
        )
        parser.add_argument(
            "--no-runner",
            action="store_true",
            help="Create only the admin and organization; runners register later.",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Create or update the admin, organization and instance runner."""
        email = str(options["admin_email"]).strip()
        password = str(options["admin_password"])
        runner_token = str(options["runner_token"]).strip()
        with_runner = not options["no_runner"]
        if not email:
            raise CommandError("--admin-email is required")
        if with_runner and not runner_token:
            raise CommandError("--runner-token is required")
        if not password and not admin_exists(email):
            raise CommandError("--admin-password is required for a new admin")

        user = ensure_admin(email, password)
        org = OrganizationService().ensure_admin_organization(
            name=str(options["organization_name"]).strip(), user=user
        )
        runner_name = "-"
        if with_runner:
            runner_name = (
                get_runner_service()
                .runner_lifecycle.ensure_runner(
                    name=str(options["runner_name"]).strip(),
                    organization=None,
                    token=runner_token,
                )
                .name
            )

        self.stdout.write(
            self.style.SUCCESS(
                "Deployment bootstrap complete: "
                f"admin={user.email}, org={org.slug}, runner={runner_name}"
            )
        )
