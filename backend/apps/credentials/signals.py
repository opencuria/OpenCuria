"""Receivers that seed the service catalog and new organizations' defaults."""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate

from apps.credentials.services import catalog
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.organizations.events import organization_created
from apps.organizations.models import Organization


def activate_global_services(*, organization: Organization, **_signal: object) -> None:
    """Start every new organization with all global services activated."""
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)


def connect(config: AppConfig) -> None:
    """Seed the catalog after migrations and give new organizations defaults."""
    post_migrate.connect(catalog.seed, sender=config)
    organization_created.connect(activate_global_services)
