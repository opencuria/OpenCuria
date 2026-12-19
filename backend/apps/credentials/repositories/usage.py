"""Persistence of the website-login usage log."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import datetime

from django.db.models import Count, Max

from apps.credentials.domain import CredentialUse
from apps.credentials.enums import CredentialUsageResult
from apps.credentials.models import Credential, CredentialUsage

#: Results after which a credential's values were in the browser.
_FILLED = (CredentialUsageResult.FILLED, CredentialUsageResult.SUBMITTED)


class CredentialUsageRepository:
    """Data access for :class:`CredentialUsage` rows."""

    @staticmethod
    def create(use: CredentialUse) -> CredentialUsage:
        """Append one usage row."""
        return CredentialUsage.objects.create(**asdict(use))

    @staticmethod
    def list_for_credential(
        credential_id: uuid.UUID, *, user_id: int | None, limit: int
    ) -> list[CredentialUsage]:
        """Newest uses of a credential; *user_id* limits them to that user's."""
        rows = CredentialUsage.objects.filter(credential_id=credential_id)
        if user_id is not None:
            rows = rows.filter(user_id=user_id)
        return list(rows.select_related("user").order_by("-created_at")[:limit])

    @staticmethod
    def filled_in_workspace(
        workspace_id: uuid.UUID,
    ) -> list[tuple[Credential, datetime]]:
        """Return the credentials filled into a workspace's browser and when."""
        rows = (
            CredentialUsage.objects.filter(
                workspace_id=workspace_id, result__in=_FILLED
            )
            .select_related("credential")
            .order_by("created_at")
        )
        return [(row.credential, row.created_at) for row in rows]

    @staticmethod
    def fill_marker(workspace_id: uuid.UUID) -> tuple[int, datetime | None]:
        """Return how many fills a workspace had and the latest one's time."""
        summary = CredentialUsage.objects.filter(
            workspace_id=workspace_id, result__in=_FILLED
        ).aggregate(count=Count("id"), latest=Max("created_at"))
        return int(summary["count"] or 0), summary["latest"]
