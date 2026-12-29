"""Query filters for what an organization may use on its and instance runners.

A runner without an organization is an instance runner: it serves every
organization. What it holds still has one owner: workspaces and captures their
organization, builds their recipe's organization; only a global recipe's build
on an instance runner belongs to the instance (owner ``None``).
"""

from __future__ import annotations

import uuid

from django.db.models import Q


def serving_runners(organization_id: uuid.UUID, *, via: str = "") -> Q:
    """Match runners (reached through the *via* lookup) serving the organization."""
    return Q(**{f"{via}organization__isnull": True}) | Q(
        **{f"{via}organization_id": organization_id}
    )


def owned_builds(organization_id: uuid.UUID | None, *, via: str = "") -> Q:
    """Match runner builds (reached through *via*) of the owner or the instance."""
    if organization_id is None:
        return Q(
            **{
                f"{via}image_definition__organization__isnull": True,
                f"{via}runner__organization__isnull": True,
            }
        )
    return Q(**{f"{via}image_definition__organization_id": organization_id}) | Q(
        **{
            f"{via}image_definition__organization__isnull": True,
            f"{via}runner__organization_id": organization_id,
        }
    )


def visible_builds(organization_id: uuid.UUID, *, via: str = "") -> Q:
    """Match the builds an organization may use: its own and the instance's."""
    return owned_builds(organization_id, via=via) | owned_builds(None, via=via)


def owned_images(organization_id: uuid.UUID | None) -> Q:
    """Match image versions of the owner or the instance (see ``ImageInstance``)."""
    built = Q(captured_image__isnull=True) & owned_builds(
        organization_id, via="build_job__"
    )
    if organization_id is None:
        return built
    return Q(captured_image__organization_id=organization_id) | built
