"""Credentials that workspace plugins require stay; removed members' connections end."""

from __future__ import annotations

import pytest

from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.deletion_guards import (
    collect_deletion_blockers,
    credential_deletion_requested,
)
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.runners import signals
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
)
from tests.apps.plugins.personal_fixtures import (
    create_plugin,
    make_caller,
    make_org,
    make_workspace,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def required_credential():
    org = make_org()
    owner = make_caller(org)
    workspace = make_workspace(owner)
    service = CredentialServiceSvc().create_secret_service(
        name="Deploy", env_var_name="DEPLOY", owner=owner.user
    )
    credential = CredentialSvc().create_personal_credential(
        service_id=service.id, name="deploy", value="v", user=owner.user, org_id=org.id
    )
    plugin = create_plugin(
        owner.user,
        org,
        credential_requirements=[{"key": "deploy", "service_id": str(service.id)}],
    )
    WorkspaceConfigurationService().update(
        workspace.id,
        WorkspaceChanges(credentials=[credential], plugin_ids=[plugin["id"]]),
        user=owner.user,
        organization_id=org.id,
    )
    return org, workspace, plugin, credential


def test_a_required_attached_credential_reports_its_workspace_plugin(
    required_credential,
):
    org, workspace, plugin, credential = required_credential
    (blocker,) = collect_deletion_blockers(credential, org_id=org.id)
    assert (blocker["workspace_id"], blocker["plugin_id"], blocker["key"]) == (
        str(workspace.id),
        str(plugin["id"]),
        "deploy",
    )


def test_unattached_credentials_are_never_blocked(required_credential):
    org, workspace, _, credential = required_credential
    workspace.credentials.remove(credential)
    assert (
        signals.block_deleting_required_plugin_credentials(credential=credential) == []
    )
    assert collect_deletion_blockers(credential, org_id=org.id) == []


@pytest.mark.parametrize("removed", ["membership", "user", "organization"])
def test_a_removed_member_s_connections_read_their_access_after_the_commit(
    monkeypatch, django_capture_on_commit_callbacks, removed
):
    told: list[int] = []
    monkeypatch.setattr(signals, "announce_ended_session", told.append)
    membership = make_caller(make_org()).user.memberships.get()
    user_id = membership.user_id
    target = membership if removed == "membership" else getattr(membership, removed)

    with django_capture_on_commit_callbacks(execute=True):
        target.delete()
        assert told == []

    assert told == [user_id]


def test_connecting_twice_registers_the_guard_once(required_credential):
    org, _, _, credential = required_credential
    signals.connect()
    signals.connect()
    assert len(collect_deletion_blockers(credential, org_id=org.id)) == 1
    assert credential_deletion_requested.has_listeners()
