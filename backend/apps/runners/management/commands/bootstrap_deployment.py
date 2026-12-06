"""Bootstrap the first admin, organization and runner of a deployment."""

from __future__ import annotations

import os

from django.core.management.base import BaseCommand, CommandError, CommandParser
from typing_extensions import override

from apps.accounts.models import User
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.services import OrganizationService
from apps.runners.models.runners import Runner
from common.utils import hash_token


class Command(BaseCommand):
    """Create the minimum data a fresh deployment needs to be usable."""

    help = (
        "Ensure that an admin user, organization and (unless --no-runner) a "
        "runner exist. install.sh passes secrets as OPENCURIA_* variables."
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
        """Create or update the admin, organization and runner."""
        email = str(options["admin_email"]).strip()
        password = str(options["admin_password"])
        runner_token = str(options["runner_token"]).strip()
        with_runner = not options["no_runner"]
        if not email:
            raise CommandError("--admin-email is required")
        if with_runner and not runner_token:
            raise CommandError("--runner-token is required")
        user_exists = User.objects.filter(email=email).exists()
        if not password and not user_exists:
            raise CommandError("--admin-password is required for a new admin")

        user = self._ensure_user(email=email, password=password)
        org = self._ensure_organization(
            name=str(options["organization_name"]).strip(),
            user=user,
        )
        runner_name = "-"
        if with_runner:
            runner_name = self._ensure_runner(
                organization=org,
                name=str(options["runner_name"]).strip(),
                runner_token=runner_token,
            ).name

        self.stdout.write(
            self.style.SUCCESS(
                "Deployment bootstrap complete: "
                f"admin={user.email}, org={org.slug}, runner={runner_name}"
            )
        )

    def _ensure_user(self, *, email: str, password: str) -> User:
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "username": email,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        if created:
            user.set_password(password)
            user.save(update_fields=["password"])
        else:
            updated_fields: list[str] = []
            if not user.is_staff:
                user.is_staff = True
                updated_fields.append("is_staff")
            if not user.is_superuser:
                user.is_superuser = True
                updated_fields.append("is_superuser")
            if password:
                user.set_password(password)
                updated_fields.append("password")
            if updated_fields:
                user.save(update_fields=updated_fields)
        return user

    def _ensure_organization(self, *, name: str, user: User) -> Organization:
        org_service = OrganizationService()
        slug = org_service.slug_for(name)
        org = Organization.objects.filter(slug=slug).first()
        if org is None:
            return org_service.create_organization(name=name, user=user)

        Membership.objects.get_or_create(
            user=user,
            organization=org,
            defaults={"role": MembershipRole.ADMIN},
        )
        Membership.objects.filter(
            user=user,
            organization=org,
        ).exclude(role=MembershipRole.ADMIN).update(role=MembershipRole.ADMIN)
        return org

    def _ensure_runner(
        self, *, organization: Organization, name: str, runner_token: str
    ) -> Runner:
        runner, _ = Runner.objects.get_or_create(
            organization=organization,
            name=name,
            defaults={
                "api_token_hash": hash_token(runner_token),
            },
        )

        update_fields: list[str] = []
        token_hash = hash_token(runner_token)
        if runner.api_token_hash != token_hash:
            runner.api_token_hash = token_hash
            update_fields.append("api_token_hash")
        if update_fields:
            runner.save(update_fields=update_fields)
        return runner
