"""Plugin setups and plugin settings of a workspace over REST, for its owner only.

The owner lists the setup state of every effective plugin that installs
software, runs a setup again (it is queued, 202) and reads and stores the
setting values of the plugins enabled in the workspace. Members never reach
these routes: without manage access the workspace does not exist for them
(404); with it they are refused as not the owner (403).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import WorkspacePluginActivation, WorkspacePluginSetup
from apps.plugins.services.plugins import (
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
    PluginSetup,
)
from apps.plugins.services.setups import PluginSetupService
from apps.runners.api import workspace_plugins as workspace_plugins_api
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.plugins.factories import without_core_plugins
from tests.apps.runners.factories import api_client, create_member, create_org
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(workspace_plugins_api)

SCRIPT = "apt-get install -y acme"
SETTINGS: list[dict[str, Any]] = [
    {
        "key": "region",
        "label": "Region",
        "type": "select",
        "options": ["eu", "us"],
        "required": True,
    },
    {"key": "verbose", "label": "Verbose", "type": "boolean"},
    {"key": "site", "label": "Site", "type": "url", "default": "https://acme.test"},
]
SETTINGS_OUT = [
    {
        "key": "region",
        "label": "Region",
        "description": "",
        "type": "select",
        "required": True,
        "default": "",
        "options": ["eu", "us"],
    },
    {
        "key": "verbose",
        "label": "Verbose",
        "description": "",
        "type": "boolean",
        "required": False,
        "default": "false",
        "options": [],
    },
    {
        "key": "site",
        "label": "Site",
        "description": "",
        "type": "url",
        "required": False,
        "default": "https://acme.test",
        "options": [],
    },
]


def _plugin(
    owner: Any,
    organization: Organization,
    *,
    name: str = "Acme",
    setup: str = SCRIPT,
    settings: list[dict[str, Any]] | None = None,
) -> uuid.UUID:
    """Create a personal plugin of *owner* with a Linux setup and settings."""
    payload = PluginService().create_plugin(
        PluginEditor(organization.id, owner),
        PluginDraft(name=name, setup=PluginSetup(linux=setup)),
        PluginComponents(
            skills=[{"name": "Use", "body": "# Use"}],
            settings=SETTINGS if settings is None else settings,
        ),
    )
    return payload["id"]


def _enable(
    workspace: Workspace, plugin_id: uuid.UUID, values: dict[str, str] | None = None
) -> WorkspacePluginActivation:
    return WorkspacePluginActivation.objects.create(
        workspace=workspace,
        plugin_id=plugin_id,
        enabled_by=workspace.created_by,
        setting_values=values or {},
    )


def _share(workspace: Workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


def _url(workspace: Workspace, suffix: str) -> str:
    return f"/api/v1/workspaces/{workspace.id}/{suffix}"


def _put(client: Client, url: str, values: dict[str, str]) -> Any:
    return client.put(
        url, data=json.dumps({"values": values}), content_type="application/json"
    )


def _stamp(workspace: Workspace, plugin_id: uuid.UUID) -> str:
    job = PluginSetupService().job(workspace, workspace.organization_id, plugin_id)
    assert job is not None
    return job.stamp


@pytest.fixture
def owner_client(owner, organization) -> Client:
    return api_client(owner, organization)


@pytest.fixture
def plugin_id(owner, organization, workspace) -> uuid.UUID:
    """An owner's plugin with a setup and settings, enabled in ``workspace``."""
    without_core_plugins(organization)
    plugin_id = _plugin(owner, organization)
    _enable(workspace, plugin_id, {"region": "eu"})
    return plugin_id


# -- Setups ----------------------------------------------------------------------


def test_the_owner_lists_setups_that_never_ran_as_pending(
    workspace, owner_client, plugin_id
):
    response = owner_client.get(_url(workspace, "plugin-setups/"))

    assert response.status_code == 200, response.content
    assert response.json() == [
        {
            "plugin_id": str(plugin_id),
            "plugin_name": "Acme",
            "icon_url": None,
            "status": "pending",
            "current": False,
            "log": "",
            "exit_code": None,
            "started_at": None,
            "finished_at": None,
        }
    ]


def test_a_finished_setup_shows_its_outcome_until_its_settings_change(
    workspace, owner_client, plugin_id
):
    WorkspacePluginSetup.objects.create(
        workspace=workspace,
        plugin_id=plugin_id,
        stamp=_stamp(workspace, plugin_id),
        status="ready",
        log="installed acme",
        exit_code=0,
    )

    [ready] = owner_client.get(_url(workspace, "plugin-setups/")).json()
    _put(
        owner_client, _url(workspace, f"plugin-settings/{plugin_id}/"), {"region": "us"}
    )
    [stale] = owner_client.get(_url(workspace, "plugin-setups/")).json()

    assert (ready["status"], ready["current"]) == ("ready", True)
    assert (ready["log"], ready["exit_code"]) == ("installed acme", 0)
    # Other settings give the script another environment: it runs again.
    assert (stale["status"], stale["current"]) == ("pending", False)
    assert stale["log"] == "installed acme"


def test_running_a_setup_again_queues_it_even_when_ready(
    workspace, owner_client, plugin_id
):
    stamp = _stamp(workspace, plugin_id)
    WorkspacePluginSetup.objects.create(
        workspace=workspace,
        plugin_id=plugin_id,
        stamp=stamp,
        status="ready",
        attempts=2,
    )

    response = owner_client.post(_url(workspace, f"plugin-setups/{plugin_id}/run/"))

    assert response.status_code == 202, response.content
    [entry] = response.json()
    assert (entry["plugin_id"], entry["status"], entry["current"]) == (
        str(plugin_id),
        "pending",
        True,
    )
    row = WorkspacePluginSetup.objects.get(workspace=workspace, plugin_id=plugin_id)
    assert (row.stamp, row.status, row.attempts) == (stamp, "pending", 0)


def test_a_first_run_creates_the_setup_row(workspace, owner_client, plugin_id):
    response = owner_client.post(_url(workspace, f"plugin-setups/{plugin_id}/run/"))

    assert response.status_code == 202
    row = WorkspacePluginSetup.objects.get(workspace=workspace, plugin_id=plugin_id)
    assert (row.stamp, row.status) == (_stamp(workspace, plugin_id), "pending")


def test_only_effective_plugins_with_a_setup_can_run_one(
    workspace, owner, organization, owner_client, plugin_id
):
    plain = _plugin(owner, organization, name="Plain", setup="", settings=[])
    _enable(workspace, plain)
    disabled = _plugin(owner, organization, name="Disabled", settings=[])

    for target in (plain, disabled, uuid.uuid4()):
        response = owner_client.post(_url(workspace, f"plugin-setups/{target}/run/"))
        assert response.status_code == 404, target
    listed = owner_client.get(_url(workspace, "plugin-setups/")).json()
    assert [entry["plugin_id"] for entry in listed] == [str(plugin_id)]
    assert not WorkspacePluginSetup.objects.exclude(plugin_id=plugin_id).exists()


# -- Settings ----------------------------------------------------------------------


def test_the_owner_lists_settings_with_values_defaults_and_missing_ones(
    workspace, owner, organization, owner_client, plugin_id
):
    second = _plugin(
        owner,
        organization,
        name="Beta",
        settings=[{"key": "team", "label": "Team", "required": True}],
    )
    _enable(workspace, second)
    _enable(workspace, _plugin(owner, organization, name="No settings", settings=[]))

    response = owner_client.get(_url(workspace, "plugin-settings/"))

    assert response.status_code == 200, response.content
    assert response.json() == [
        {
            "plugin_id": str(plugin_id),
            "plugin_name": "Acme",
            "settings": SETTINGS_OUT,
            "values": {"region": "eu", "verbose": "false", "site": "https://acme.test"},
            "missing": [],
        },
        {
            "plugin_id": str(second),
            "plugin_name": "Beta",
            "settings": [
                {
                    "key": "team",
                    "label": "Team",
                    "description": "",
                    "type": "text",
                    "required": True,
                    "default": "",
                    "options": [],
                }
            ],
            "values": {"team": ""},
            "missing": ["Team"],
        },
    ]


def test_the_owner_stores_validated_setting_values(workspace, owner_client, plugin_id):
    response = _put(
        owner_client,
        _url(workspace, f"plugin-settings/{plugin_id}/"),
        {"region": "us", "verbose": "yes", "site": ""},
    )

    assert response.status_code == 200, response.content
    assert response.json()["values"] == {
        "region": "us",
        "verbose": "true",
        "site": "https://acme.test",
    }
    assert response.json()["missing"] == []
    activation = WorkspacePluginActivation.objects.get(
        workspace=workspace, plugin_id=plugin_id
    )
    assert activation.setting_values == {"region": "us", "verbose": "true"}


@pytest.mark.parametrize(
    ("values", "message"),
    [
        pytest.param(
            {"region": "eu", "color": "red"}, "Unknown setting: color", id="unknown"
        ),
        pytest.param(
            {"region": "asia"}, "Region must be one of the options", id="option"
        ),
        pytest.param({"verbose": "true"}, "Missing setting: Region", id="missing"),
        pytest.param(
            {"region": "eu", "verbose": "maybe"},
            "Verbose must be yes or no",
            id="boolean",
        ),
        pytest.param(
            {"region": "eu", "site": "http://acme.test"},
            "Site must be an HTTPS URL",
            id="url",
        ),
        pytest.param({"region": "eu\nus"}, "line breaks", id="line-break"),
    ],
)
def test_invalid_setting_values_are_refused_and_nothing_changes(
    workspace, owner_client, plugin_id, values: dict[str, str], message: str
):
    response = _put(
        owner_client, _url(workspace, f"plugin-settings/{plugin_id}/"), values
    )

    assert response.status_code == 400
    assert response.json()["code"] == "validation_error"
    assert message in response.json()["detail"]
    activation = WorkspacePluginActivation.objects.get(
        workspace=workspace, plugin_id=plugin_id
    )
    assert activation.setting_values == {"region": "eu"}


def test_settings_of_plugins_not_enabled_here_are_not_found(
    workspace, owner, organization, owner_client, plugin_id
):
    elsewhere = _plugin(owner, organization, name="Elsewhere")

    for target in (elsewhere, uuid.uuid4()):
        response = _put(
            owner_client,
            _url(workspace, f"plugin-settings/{target}/"),
            {"region": "eu"},
        )
        assert response.status_code == 404, target
    assert not WorkspacePluginActivation.objects.filter(plugin_id=elsewhere).exists()


# -- Access --------------------------------------------------------------------------

#: Each route, its request body and the API key scope it needs.
ROUTES = [
    pytest.param(
        "get", "plugin-setups/", None, APIKeyPermission.WORKSPACES_READ, id="setups"
    ),
    pytest.param(
        "post",
        "plugin-setups/{plugin}/run/",
        None,
        APIKeyPermission.WORKSPACES_UPDATE,
        id="run",
    ),
    pytest.param(
        "get", "plugin-settings/", None, APIKeyPermission.WORKSPACES_READ, id="settings"
    ),
    pytest.param(
        "put",
        "plugin-settings/{plugin}/",
        {"values": {"region": "us"}},
        APIKeyPermission.WORKSPACES_UPDATE,
        id="put",
    ),
]


def _send(
    client: Client,
    method: str,
    workspace: Workspace,
    suffix: str,
    plugin_id: uuid.UUID,
    payload: dict[str, Any] | None,
) -> Any:
    url = _url(workspace, suffix.format(plugin=plugin_id))
    if payload is None:
        return getattr(client, method)(url)
    return getattr(client, method)(
        url, data=json.dumps(payload), content_type="application/json"
    )


def _unchanged(workspace: Workspace, plugin_id: uuid.UUID) -> None:
    assert not WorkspacePluginSetup.objects.filter(workspace=workspace).exists()
    activation = WorkspacePluginActivation.objects.get(
        workspace=workspace, plugin_id=plugin_id
    )
    assert activation.setting_values == {"region": "eu"}


@pytest.mark.parametrize(("method", "suffix", "payload", "scope"), ROUTES)
@pytest.mark.parametrize(
    ("sharing", "status"),
    [
        (WorkspaceSharing.PRIVATE, 404),
        (WorkspaceSharing.PREVIEWS, 404),
        (WorkspaceSharing.USE, 404),
        # Managing members are refused by name: the plugins are the owner's.
        (WorkspaceSharing.MANAGE, 403),
    ],
)
def test_members_never_reach_the_owners_plugins(
    workspace,
    colleague,
    organization,
    plugin_id,
    method: str,
    suffix: str,
    payload: dict[str, Any] | None,
    scope: APIKeyPermission,
    sharing: str,
    status: int,
):
    _share(workspace, sharing)
    member = api_client(colleague, organization)

    response = _send(member, method, workspace, suffix, plugin_id, payload)

    assert response.status_code == status, response.content
    if status == 403:
        assert response.json()["code"] == "owner_required"
    _unchanged(workspace, plugin_id)


@pytest.mark.parametrize(("method", "suffix", "payload", "scope"), ROUTES)
def test_admins_and_other_organizations_do_not_find_the_workspace(
    workspace,
    admin,
    organization,
    plugin_id,
    method: str,
    suffix: str,
    payload: dict[str, Any] | None,
    scope: APIKeyPermission,
):
    elsewhere = create_org("elsewhere")
    callers = [
        api_client(admin, organization),
        api_client(create_member(elsewhere), elsewhere),
    ]

    for caller in callers:
        response = _send(caller, method, workspace, suffix, plugin_id, payload)
        assert response.status_code == 404, response.content
    _unchanged(workspace, plugin_id)


@pytest.mark.parametrize(("method", "suffix", "payload", "scope"), ROUTES)
def test_each_route_needs_its_api_key_scope(
    workspace,
    owner,
    organization,
    plugin_id,
    method: str,
    suffix: str,
    payload: dict[str, Any] | None,
    scope: APIKeyPermission,
):
    others = [permission for permission in APIKeyPermission if permission != scope]
    limited = api_client(owner, organization, others)

    refused = _send(limited, method, workspace, suffix, plugin_id, payload)
    anonymous = _send(Client(), method, workspace, suffix, plugin_id, payload)

    assert refused.status_code == 403
    assert refused.json()["code"] == "permission_denied"
    assert anonymous.status_code == 401
    _unchanged(workspace, plugin_id)


def test_the_owners_admin_role_changes_nothing(
    workspace, owner, organization, plugin_id
):
    """An owner who is also an organization admin still reaches their workspace."""
    Membership.objects.filter(user=owner, organization=organization).update(
        role=MembershipRole.ADMIN
    )

    response = api_client(owner, organization).get(_url(workspace, "plugin-setups/"))

    assert response.status_code == 200
    assert [entry["plugin_id"] for entry in response.json()] == [str(plugin_id)]
