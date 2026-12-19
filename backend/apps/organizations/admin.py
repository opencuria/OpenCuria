"""Django admin registrations for organizations, memberships and invitations."""

from __future__ import annotations

from django.contrib import admin

from .models import Invitation, Membership, Organization


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin[Organization]):
    """Organizations with Django's default admin."""


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin[Membership]):
    """Memberships with Django's default admin."""


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin[Invitation]):
    """Open invitations; links are shown once in the app, only hashes stay here."""

    list_display = ["email", "organization", "role", "expires_at", "created_at"]
    search_fields = ["email", "organization__name"]
    readonly_fields = ["token_hash", "created_at"]
    raw_id_fields = ["invited_by"]
