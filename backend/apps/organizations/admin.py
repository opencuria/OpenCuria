"""Django admin registrations for organizations and memberships."""

from __future__ import annotations

from django.contrib import admin

from .models import Membership, Organization


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin[Organization]):
    """Organizations with Django's default admin."""


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin[Membership]):
    """Memberships with Django's default admin."""
