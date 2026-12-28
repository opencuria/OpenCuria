"""Remembered actions with wildcards become grants for exactly that action."""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.apps import apps

from apps.harness.permissions.repositories import AllowlistRepository
from apps.harness.permissions.scopes import permission_scope

MIGRATION = importlib.import_module(
    "apps.harness.migrations.0010_exact_allowlist_grants"
)


@pytest.mark.django_db
def test_only_plain_grants_with_wildcards_change():
    redacted = permission_scope("curl --token abc", "curl --token [redacted]")
    organization_id = uuid.uuid4()
    for pattern in ("rm build/*", "ls -la", redacted):
        AllowlistRepository.add(
            organization_id=organization_id,
            workspace_id=None,
            tool="bash",
            pattern=pattern,
        )

    MIGRATION.grant_exact_actions(apps, None)

    assert set(
        AllowlistRepository.patterns_for(
            organization_id=organization_id, tool="bash", workspace_id=None
        )
    ) == {permission_scope("rm build/*", "rm build/*"), "ls -la", redacted}
