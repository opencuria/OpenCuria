"""Desktop and terminal REST endpoints: owner-only access and availability."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from unittest.mock import AsyncMock, Mock

import pytest
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import APIKey, APIKeyPermission
from apps.accounts.services.sessions import api_key_ref, session_ref
from apps.organizations.models import MembershipRole
from apps.runners.api import interactive_sessions as interactive_sessions_api
from apps.runners.api import workspaces as workspaces_api
from apps.runners.enums import RunnerStatus
from apps.runners.services.composition import RunnerService
from common.tickets import DESKTOP_TICKETS, EntryGrant
from tests.apps.runners.factories import (
    api_client,
    create_member,
    create_org,
    create_user,
    create_workspace,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(interactive_sessions_api, workspaces_api)
DESKTOP = [APIKeyPermission.TERMINAL_ACCESS]
CONTROL = ["take-control", "release-control"]
ACTIONS = ["clipboard/read", "clipboard/write", *CONTROL]
VIEWER = uuid.UUID("00000000-0000-4000-8000-000000000001")


class FakeInput:
    """The runner's lease ledger as far as desktop control needs it."""

    def __init__(self) -> None:
        self.lease_state = "held"
        self.owner: str | None = None
        self.busy = False
        self.calls: list[str] = []

    async def handle(self, _service, _workspace_id, action, args):
        self.calls.append(action)
        if action == "lease_status":
            return {"lease_state": self.lease_state, "epoch": "e", "revision": 1}
        if action == "input_acquire":
            if self.busy:
                return {"ok": False, "busy": True, "user_control": True}
            self.owner = args["lease_id"]
            return {"ok": True, "user_generation": 1}
        if action == "input_release":
            owned = self.owner == args["lease_id"]
            self.owner = None if owned else self.owner
            return {"ok": True, "owned": owned}
        if action == "input_status":
            return {
                "ok": True,
                "user_control": self.owner is not None or self.busy,
                "input_owner": self.owner,
            }
        raise AssertionError(f"unexpected desktop action {action}")


@pytest.fixture
def desktop(workspace, monkeypatch):
    """Real service policy; only runner and harness transport are replaced."""
    ledger = FakeInput()
    gateway = Mock(
        busy_workspace_ids=Mock(return_value=set()),
        has_busy_computeruse_session=Mock(return_value=False),
        desktop_action=AsyncMock(side_effect=ledger.handle),
    )
    gateway.ledger = ledger
    service = RunnerService(harness_gateway=gateway)
    service.runner_transport.call_runner = AsyncMock(
        return_value={"ok": True, "text": "clipboard"}
    )
    monkeypatch.setitem(
        service.session_store.state.desktops, str(workspace.id), {"computer_use": False}
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    gateway.emit = emit
    return service, gateway


def _desktop(
    client, workspace_id, action: str, payload: Mapping[str, object] | None = None
):
    """Call a desktop route with its body contract (status is a GET)."""
    url = f"/api/v1/workspaces/{workspace_id}/desktop/{action}/"
    if action == "status":
        return client.get(url)
    if payload is None and action == "clipboard/write":
        payload = {"text": "new clipboard"}
    if payload is None and action in CONTROL:
        payload = {"viewer_client_id": str(VIEWER)}
    body = b"" if payload is None else json.dumps(payload)
    return client.generic("POST", url, body, content_type="application/json")


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    "actor",
    [
        "owner",
        "admin",
        "member",
        "nonmember",
        "other_org_admin",
        "missing_org",
        "missing_workspace",
    ],
)
def test_desktops_are_private_to_their_owner(
    desktop, workspace, owner, organization, action, actor
):
    """Administering the organization grants no desktop access."""
    service, gateway = desktop
    user, org, target = owner, organization, workspace.id
    if actor in {"admin", "member"}:
        user = create_member(organization, role=actor)
    elif actor == "nonmember":
        user = create_user()
    elif actor == "other_org_admin":
        org = create_org()
        create_member(org, owner, role=MembershipRole.ADMIN)
    elif actor == "missing_org":
        org = type(organization)(id=uuid.uuid4())
    elif actor == "missing_workspace":
        target = uuid.uuid4()

    response = _desktop(api_client(user, org, DESKTOP), target, action)

    if actor != "owner":
        assert response.status_code == 404, response.content
        assert response.json() == {
            "detail": f"Workspace '{target}' not found",
            "code": "not_found",
            "gaps": None,
        }
        service.runner_transport.call_runner.assert_not_awaited()
        gateway.desktop_action.assert_not_awaited()
    elif action in CONTROL:
        taken = action == "take-control"
        assert response.json() == {"user_control": taken, "own_control": taken}
        service.runner_transport.call_runner.assert_not_awaited()
        gateway.emit.assert_awaited_once()
        assert gateway.emit.await_args.args[1] == {
            "workspace_id": str(workspace.id),
            "user_control": taken,
        }
    else:
        assert response.json() == {"text": "clipboard"}
        events = [
            call.args[1]
            for call in service.runner_transport.call_runner.await_args_list
        ]
        assert events == (
            ["desktop:clipboard_read"]
            if action == "clipboard/read"
            else ["desktop:clipboard_write", "desktop:clipboard_read"]
        )


@pytest.mark.parametrize("action", ["status", *ACTIONS])
@pytest.mark.parametrize("blocked_by", ["capture", "offline"])
def test_capture_fences_every_desktop_action(
    desktop, workspace, owner, organization, action, blocked_by
):
    """Nothing reaches a runner that is offline or capturing the workspace."""
    service, gateway = desktop
    if blocked_by == "capture":
        workspace.active_operation = "capturing_image"
        workspace.save(update_fields=["active_operation"])
    else:
        workspace.runner.status = RunnerStatus.OFFLINE
        workspace.runner.save(update_fields=["status"])

    response = _desktop(api_client(owner, organization, DESKTOP), workspace.id, action)

    assert response.status_code == 409, response.content
    assert response.json()["code"] == "conflict"
    gateway.desktop_action.assert_not_awaited()
    service.runner_transport.call_runner.assert_not_awaited()


@pytest.mark.parametrize("action", ["status", "take-control"])
def test_ownership_is_checked_before_availability(
    desktop, workspace, colleague, organization, monkeypatch, action
):
    """Another owner learns nothing about the workspace's lifecycle state."""
    service, _ = desktop
    monkeypatch.setattr(
        service.ownership,
        "ensure_workspace_available",
        Mock(side_effect=AssertionError("availability disclosed")),
    )

    response = _desktop(
        api_client(colleague, organization, DESKTOP), workspace.id, action
    )

    assert response.status_code == 404


@pytest.mark.parametrize("action", CONTROL)
def test_desktop_control_needs_terminal_access(workspace, owner, organization, action):
    client = api_client(owner, organization, [APIKeyPermission.WORKSPACES_READ])

    response = _desktop(client, workspace.id, action)

    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


def test_taking_control_never_stops_agents_and_needs_an_open_viewer(
    desktop, workspace, owner, organization
):
    _service, gateway = desktop
    client = api_client(owner, organization, DESKTOP)
    gateway.ledger.lease_state = "released"

    closed = _desktop(client, workspace.id, "take-control")

    assert closed.status_code == 409
    assert closed.json()["detail"] == "Open the desktop before taking control"
    assert "input_acquire" not in gateway.ledger.calls
    gateway.ledger.lease_state = "held"
    gateway.ledger.busy = True

    contested = _desktop(client, workspace.id, "take-control")

    assert contested.status_code == 409
    assert contested.json()["detail"] == "Another user controls the desktop"
    gateway.emit.assert_not_awaited()


def test_status_tells_whether_this_viewer_controls_the_desktop(
    desktop, workspace, owner, organization
):
    client = api_client(owner, organization, DESKTOP)
    _desktop(client, workspace.id, "take-control")

    own = client.get(
        f"/api/v1/workspaces/{workspace.id}/desktop/status/?viewer_client_id={VIEWER}"
    )
    other = client.get(
        f"/api/v1/workspaces/{workspace.id}/desktop/status/"
        f"?viewer_client_id={uuid.uuid4()}"
    )

    assert (own.json()["user_control"], own.json()["own_control"]) == (True, True)
    assert (other.json()["user_control"], other.json()["own_control"]) == (
        True,
        False,
    )


def test_a_user_in_control_can_copy_the_selection_while_an_agent_runs(
    desktop, workspace, owner, organization, monkeypatch
):
    service, _gateway = desktop
    monkeypatch.setitem(
        service.session_store.state.desktops, str(workspace.id), {"computer_use": True}
    )
    client = api_client(owner, organization, DESKTOP)
    copy = {"copy_selection": True}

    assert _desktop(client, workspace.id, "clipboard/read", copy).status_code == 409
    _desktop(client, workspace.id, "take-control")

    assert _desktop(client, workspace.id, "clipboard/read", copy).status_code == 200


def test_org_admin_cannot_read_another_members_clipboard(
    desktop, workspace, admin, organization
):
    """Workspaces are private: administering the org grants no clipboard access."""
    service, _ = desktop
    client = api_client(admin, organization, [APIKeyPermission.TERMINAL_ACCESS])

    response = _desktop(
        client, workspace.id, "clipboard/read", {"copy_selection": True}
    )

    assert response.status_code == 404, response.content
    service.runner_transport.call_runner.assert_not_awaited()


@pytest.mark.parametrize(
    ("payload", "status", "forwarded"),
    [
        ({"copy_selection": True, "shift": True}, 200, {"copy_selection": True}),
        ({"copy_selection": "true"}, 422, None),
        ({"shift": True}, 422, None),
        ({"copy_selection": True, "unrecognized": False}, 422, None),
    ],
)
def test_clipboard_read_options_are_strict(
    desktop, workspace, owner, organization, payload, status, forwarded
):
    service, _ = desktop
    client = api_client(owner, organization, [APIKeyPermission.TERMINAL_ACCESS])

    response = _desktop(client, workspace.id, "clipboard/read", payload)

    assert response.status_code == status, response.content
    if forwarded:
        rpc = service.runner_transport.call_runner.await_args
        assert rpc.args[2]["copy_selection"] is True
        assert rpc.args[2]["shift"] is True
    else:
        service.runner_transport.call_runner.assert_not_awaited()


def test_clipboard_failures_never_expose_runner_details(
    desktop, workspace, owner, organization
):
    service, _ = desktop
    service.runner_transport.call_runner.side_effect = RuntimeError("private payload")
    client = api_client(owner, organization, [APIKeyPermission.TERMINAL_ACCESS])

    response = _desktop(
        client, workspace.id, "clipboard/read", {"copy_selection": True}
    )

    assert response.status_code == 409
    assert (
        response.json()["detail"] == "Unable to copy the desktop selection. Try again."
    )
    assert "private payload" not in response.content.decode()


@pytest.mark.parametrize("actor", ["owner", "admin", "colleague"])
def test_desktop_tickets_are_issued_to_the_owner_only(
    request, workspace, owner, organization, actor
):
    """A ticket is bound to its user and workspace."""
    user = request.getfixturevalue(actor)
    client = api_client(user, organization, [APIKeyPermission.TERMINAL_ACCESS])

    response = client.post(f"/api/v1/workspaces/{workspace.id}/desktop/ticket/")

    if actor != "owner":
        assert response.status_code == 404
        return
    ticket = response.json()["ticket"]
    assert response.json()["expires_in"] == 60
    other = create_workspace(runner=workspace.runner, created_by=owner)
    assert DESKTOP_TICKETS.redeem_ticket(ticket, str(other.id)) is None
    # An API key's ticket ends with the key, which is managed on its own.
    key = APIKey.objects.get(user=owner)
    assert DESKTOP_TICKETS.redeem_ticket(ticket, str(workspace.id)) == EntryGrant(
        user_id=owner.id, session=api_key_ref(key.id)
    )


def test_desktop_tickets_name_the_login_session_that_asked(
    workspace, owner, organization
):
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(owner)
    session_id = backend.validate_access_token(tokens.access_token).session_id
    client = Client(
        headers={
            "Authorization": f"Bearer {tokens.access_token}",
            "X-Organization-Id": str(organization.id),
        }
    )

    response = client.post(f"/api/v1/workspaces/{workspace.id}/desktop/ticket/")

    assert response.status_code == 200
    ticket = response.json()["ticket"]
    assert DESKTOP_TICKETS.redeem_ticket(ticket, str(workspace.id)) == EntryGrant(
        user_id=owner.id, session=session_ref(session_id)
    )


@pytest.mark.parametrize(
    "route", ["desktop/", "desktop/stop/", "desktop/renew/", "desktop/ticket/"]
)
def test_viewer_routes_need_terminal_access_and_an_intent(
    workspace, owner, organization, route
):
    intent = {"viewer_client_id": str(uuid.uuid4()), "intent_revision": 1}
    url = f"/api/v1/workspaces/{workspace.id}/{route}"
    read_only = api_client(owner, organization, [APIKeyPermission.WORKSPACES_READ])

    assert (
        read_only.post(url, json.dumps(intent), "application/json").status_code == 403
    )
    if route != "desktop/ticket/":
        terminal = api_client(owner, organization, [APIKeyPermission.TERMINAL_ACCESS])
        assert terminal.post(url, "{}", "application/json").status_code == 422


@pytest.mark.parametrize("route", ["desktop/", "desktop/stop/", "desktop/renew/"])
@pytest.mark.parametrize("actor", ["admin", "other_org_owner"])
def test_viewer_routes_hide_other_users_desktops(
    desktop, workspace, owner, admin, organization, route, actor
):
    service, _ = desktop
    user, org = admin, organization
    if actor == "other_org_owner":
        user, org = owner, create_org()
        create_member(org, owner, role=MembershipRole.ADMIN)
    intent = {"viewer_client_id": str(uuid.uuid4()), "intent_revision": 1}

    response = api_client(user, org, [APIKeyPermission.TERMINAL_ACCESS]).post(
        f"/api/v1/workspaces/{workspace.id}/{route}",
        json.dumps(intent),
        "application/json",
    )

    assert response.status_code == 404, response.content
    service.runner_transport.call_runner.assert_not_awaited()


@pytest.mark.parametrize(("width", "status"), [(1280, 200), (1281, 422)])
def test_desktop_geometry_is_validated_and_saved_for_the_next_start(
    workspace, owner, organization, width, status
):
    client = api_client(owner, organization, [APIKeyPermission.WORKSPACES_UPDATE])

    response = client.patch(
        f"/api/v1/workspaces/{workspace.id}/",
        data={"desktop_width": width, "desktop_height": 720},
        content_type="application/json",
    )

    assert response.status_code == status
    workspace.refresh_from_db()
    assert workspace.desktop_width == (1280 if status == 200 else 1920)
    if status == 200:
        assert response.json()["desktop_height"] == workspace.desktop_height == 720
