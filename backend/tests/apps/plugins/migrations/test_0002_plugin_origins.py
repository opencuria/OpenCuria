"""Existing plugins get their origin; Computer Use becomes core."""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.organizations.models import Organization
from apps.plugins.bundled import computer_use, control
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    WorkspacePluginActivation,
)
from apps.runners.models.runners import Runner
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace

MIGRATION = importlib.import_module("apps.plugins.migrations.0002_plugin_origins")
BEFORE = [("plugins", "0001_initial")]
AFTER = [("plugins", "0002_plugin_origins")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _latest() -> list[tuple[str, str]]:
    """The newest migrations, which every other test expects."""
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


# Migrating the schema needs a real transaction, not the test's rollback.
@pytest.mark.django_db(transaction=True)
def test_origins_follow_owner_and_organization_and_core_loses_activations():
    owner = create_user(email=f"mig-{uuid.uuid4().hex[:8]}@example.com")
    organization = Organization.objects.create(
        name="Mig", slug=f"mig-{uuid.uuid4().hex[:8]}"
    )
    runner = Runner.objects.create(
        organization=organization, api_token_hash=uuid.uuid4().hex
    )
    workspace = create_workspace(runner=runner, created_by=owner)
    try:
        _migrate(BEFORE)
        state = MigrationExecutor(connection).loader.project_state(BEFORE).apps
        plugins = state.get_model("plugins", "Plugin")
        personal = plugins.objects.create(name="Mine", slug="mine", owner_id=owner.id)
        shared = plugins.objects.create(
            name="Org", slug="org", organization_id=organization.id
        )
        for model in ("OrgPluginActivation", "WorkspacePluginActivation"):
            activations = state.get_model("plugins", model).objects
            for plugin_id in (computer_use.PLUGIN_ID, control.PLUGIN_ID):
                if model == "OrgPluginActivation":
                    activations.create(
                        organization_id=organization.id, plugin_id=plugin_id
                    )
                else:
                    activations.create(workspace_id=workspace.id, plugin_id=plugin_id)
        _migrate(AFTER)
    finally:
        _migrate(_latest())

    assert Plugin.objects.get(id=personal.id).origin == "personal"
    assert Plugin.objects.get(id=shared.id).origin == "organization"
    assert MIGRATION.COMPUTER_USE_PLUGIN_ID == computer_use.PLUGIN_ID
    assert Plugin.objects.get(id=computer_use.PLUGIN_ID).origin == "core"
    assert Plugin.objects.get(id=control.PLUGIN_ID).origin == "catalog"
    for model in (OrgPluginActivation, WorkspacePluginActivation):
        kept = set(model.objects.values_list("plugin_id", flat=True))
        assert computer_use.PLUGIN_ID not in kept
        assert control.PLUGIN_ID in kept
