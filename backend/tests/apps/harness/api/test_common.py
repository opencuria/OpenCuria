"""Shared harness REST helpers: error answers, members, owned sessions, owner actions."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.utils import timezone
from ninja import Status
from ninja.errors import AuthenticationError as NinjaAuthenticationError

from apps.harness.api import common
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.organizations.models import Membership, MembershipRole
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.workspaces import Workspace
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.harness.support.helpers import create_session


def _request(user: Any, org_id: object | None) -> Any:
    headers = {} if org_id is None else {"X-Organization-Id": str(org_id)}
    request = RequestFactory().get("/", headers=headers)
    request.user = user
    return request


def _admin(org) -> Any:
    admin = create_user(f"admin-{uuid.uuid4().hex[:8]}@example.com", "secret")
    Membership.objects.create(user=admin, organization=org, role=MembershipRole.ADMIN)
    return admin


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  title  ", "title"), ("", None), ("   ", None), (None, None)],
)
def test_non_empty_strips_and_reads_blank_as_no_change(value, expected):
    assert common.non_empty(value) == expected


@pytest.mark.parametrize(
    ("error", "status", "detail", "code"),
    [
        (AuthenticationError("No access"), 403, "No access", "authentication_error"),
        (
            NotFoundError("HarnessSession", "s1"),
            404,
            "HarnessSession 's1' not found",
            "not_found",
        ),
        (ConflictError("Busy", code="busy"), 409, "Busy", "busy"),
        (RunnerOfflineError("r1"), 409, "Runner 'r1' is offline", "conflict"),
        (InvalidRequestError("Bad header"), 400, "Bad header", "validation_error"),
        (ValueError("Prompt is empty"), 400, "Prompt is empty", "validation_error"),
    ],
)
def test_errors_answer_by_their_type(error, status, detail, code):
    answer = common.error_answer(error)
    assert answer.status_code == status
    assert answer.value == {"detail": detail, "code": code}


def test_authentication_failures_can_answer_401():
    answer = common.error_answer(AuthenticationError("Sign in"), auth_status=401)
    assert answer.status_code == 401
    assert answer.value == {"detail": "Sign in", "code": "authentication_error"}
    # The status only applies to authentication failures.
    assert common.error_answer(NotFoundError("X"), auth_status=401).status_code == 404


def test_a_member_is_the_caller_and_the_organization_of_the_request(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    caller = common.member(_request(owner, org.id))
    assert (caller.org_id, caller.user) == (org.id, owner)


def test_member_refuses_missing_header_strangers_and_anonymous_callers(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    with pytest.raises(InvalidRequestError, match="X-Organization-Id header"):
        common.member(_request(owner, None))
    with pytest.raises(InvalidRequestError, match="Invalid X-Organization-Id"):
        common.member(_request(owner, "not-a-uuid"))
    outsider = create_user(f"outsider-{uuid.uuid4().hex[:8]}@example.com", "secret")
    with pytest.raises(NotFoundError, match="Organization"):
        common.member(_request(outsider, org.id))
    with pytest.raises(NinjaAuthenticationError):
        common.member(_request(AnonymousUser(), org.id))


def test_member_refuses_a_deactivated_account(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    with pytest.raises(NotFoundError, match="Organization"):
        common.member(_request(owner, org.id))


def test_only_the_owner_confirms_a_workspace(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    owned, foreign = api_setup["owned"], api_setup["foreign"]
    assert (
        common.usable_workspace_id(_request(owner, org.id), org.id, owned.id)
        == owned.id
    )
    admin = _admin(org)
    for caller, workspace in ((owner, foreign), (admin, owned)):
        with pytest.raises(NotFoundError) as caught:
            common.usable_workspace_id(_request(caller, org.id), org.id, workspace.id)
        assert caught.value.message == f"Workspace '{workspace.id}' not found"


def test_shared_workspaces_are_confirmed_up_to_their_sharing(api_setup):
    org, member, owned = api_setup["org"], api_setup["stranger"], api_setup["owned"]
    request = _request(member, org.id)
    Workspace.objects.filter(id=owned.id).update(sharing=WorkspaceSharing.PREVIEWS)
    assert (
        common.usable_workspace_id(request, org.id, owned.id, WorkspaceAccess.PREVIEWS)
        == owned.id
    )
    with pytest.raises(NotFoundError):
        common.usable_workspace_id(request, org.id, owned.id)

    Workspace.objects.filter(id=owned.id).update(sharing=WorkspaceSharing.USE)
    assert common.usable_workspace_id(request, org.id, owned.id) == owned.id
    with pytest.raises(NotFoundError) as caught:
        common.usable_workspace_id(request, org.id, owned.id, WorkspaceAccess.MANAGE)
    assert caught.value.message == f"Workspace '{owned.id}' not found"


def test_removing_a_session_needs_its_starter_or_management(api_setup):
    org, owner, member = api_setup["org"], api_setup["owner"], api_setup["stranger"]
    owned = api_setup["owned"]
    Workspace.objects.filter(id=owned.id).update(sharing=WorkspaceSharing.USE)
    owners = create_session(owned, created_by_id=owner.id)
    theirs = create_session(owned, created_by_id=member.id)

    common.require_session_removal(_request(member, org.id), org.id, theirs)
    common.require_session_removal(_request(owner, org.id), org.id, theirs)
    with pytest.raises(AuthenticationError, match="who manages its workspace"):
        common.require_session_removal(_request(member, org.id), org.id, owners)
    Workspace.objects.filter(id=owned.id).update(sharing=WorkspaceSharing.MANAGE)
    common.require_session_removal(_request(member, org.id), org.id, owners)


def test_an_unknown_workspace_names_only_the_requested_id(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    missing = uuid.uuid4()
    with pytest.raises(NotFoundError) as caught:
        common.usable_workspace_id(_request(owner, org.id), org.id, missing)
    assert caught.value.message == f"Workspace '{missing}' not found"


def test_owned_session_requires_the_workspace_owner(api_setup):
    org, owner, stranger = api_setup["org"], api_setup["owner"], api_setup["stranger"]
    session = create_session(api_setup["owned"])
    found = common.usable_session(_request(owner, org.id), org.id, session.id)
    assert found.id == session.id
    with pytest.raises(NotFoundError, match="Workspace"):
        common.usable_session(_request(stranger, org.id), org.id, session.id)
    missing = uuid.uuid4()
    with pytest.raises(NotFoundError, match=f"HarnessSession '{missing}'"):
        common.usable_session(_request(owner, org.id), org.id, missing)


@pytest.mark.parametrize(
    ("engine", "creator", "caller", "allowed"),
    [
        ("native", "stranger", "owner", True),
        ("native", None, "owner", True),
        ("claude", "owner", "owner", True),
        ("claude", "stranger", "owner", False),
        ("codex", None, "owner", False),
    ],
)
def test_personal_engine_sessions_are_driven_only_by_their_owner(
    api_setup, engine, creator, caller, allowed
):
    session = create_session(
        api_setup["owned"],
        harness_id=engine,
        created_by_id=None if creator is None else api_setup[creator].id,
    )
    denied = common.owner_denied(session, api_setup[caller])
    if allowed:
        assert denied is None
        common.require_session_owner(session, api_setup[caller])
        return
    assert denied is not None
    assert denied.status_code == 403
    assert denied.value == {
        "detail": "Only the session owner may use its external engine connection",
        "code": "permission_denied",
    }
    with pytest.raises(AuthenticationError):
        common.require_session_owner(session, api_setup[caller])


def test_organization_settings_need_an_admin(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    assert common.org_admin_denied(_request(_admin(org), org.id), org.id) is None
    denied = common.org_admin_denied(_request(owner, org.id), org.id)
    assert denied is not None
    assert denied.status_code == 403
    assert denied.value == {"detail": "Admin role required", "code": "forbidden"}
    outsider = create_user(f"outsider-{uuid.uuid4().hex[:8]}@example.com", "secret")
    with pytest.raises(NotFoundError, match="Organization"):
        common.org_admin_denied(_request(outsider, org.id), org.id)


def test_session_answers_carry_unread_and_attention_flags(api_setup):
    org, workspace = api_setup["org"], api_setup["owned"]
    session = create_session(workspace, title="Plain")
    plain = common.session_out(session)
    assert (plain.id, plain.title) == (session.id, "Plain")
    assert (plain.unread, plain.manual_unread, plain.needs_attention) == (
        False,
        False,
        False,
    )
    HarnessSession.objects.filter(id=session.id).update(manual_unread_at=timezone.now())
    QuestionRequestRepository.create(
        organization_id=org.id,
        session_id=session.id,
        workspace_id=workspace.id,
        questions=[{"question": "Which one?"}],
    )
    # fresh_session_out re-reads the row instead of mapping a stale instance.
    fresh = common.fresh_session_out(session.id)
    assert (fresh.unread, fresh.manual_unread) == (True, True)
    assert (fresh.needs_attention, fresh.attention_kind) == (True, "question")
    assert common.session_out(session).manual_unread is False


class _UnansweredError(Exception):
    """An error type a route does not answer."""


@pytest.mark.django_db(transaction=True)
async def test_owner_action_runs_on_an_owned_session(api_setup, monkeypatch):
    org, owner = api_setup["org"], api_setup["owner"]
    service = object()
    monkeypatch.setattr(common, "resolve_harness_service", lambda: service)
    session = await _session(api_setup["owned"], harness_id="claude", owner=owner)
    seen: list[common.SessionRequest] = []

    async def action(call: common.SessionRequest) -> Status[dict[str, str]]:
        seen.append(call)
        return Status(200, {"ok": "yes"})

    answer = await common.owner_action(
        _request(owner, org.id), session.id, action, (ValueError,)
    )
    assert (answer.status_code, answer.value) == (200, {"ok": "yes"})
    [call] = seen
    assert (call.caller.org_id, call.caller.user, call.service) == (
        org.id,
        owner,
        service,
    )
    assert call.session.id == session.id


@pytest.mark.django_db(transaction=True)
async def test_owner_action_refuses_other_callers_before_the_action(api_setup):
    org, owner, stranger = api_setup["org"], api_setup["owner"], api_setup["stranger"]
    calls: list[object] = []

    async def action(call: common.SessionRequest) -> Status[dict[str, str]]:
        calls.append(call)
        return Status(200, {})

    # Somebody else's personal engine session in the caller's own workspace.
    foreign_engine = await _session(
        api_setup["owned"], harness_id="codex", owner=stranger
    )
    denied = await common.owner_action(
        _request(owner, org.id), foreign_engine.id, action, (ValueError,)
    )
    assert denied.status_code == 403
    assert denied.value["code"] == "permission_denied"
    # A session in another member's workspace reads as missing; the route
    # answers it only when NotFoundError is one of its errors.
    elsewhere = await _session(
        api_setup["foreign"], harness_id="native", owner=stranger
    )
    missing = await common.owner_action(
        _request(owner, org.id), elsewhere.id, action, (NotFoundError,)
    )
    assert missing.status_code == 404
    with pytest.raises(NotFoundError):
        await common.owner_action(
            _request(owner, org.id), elsewhere.id, action, (ValueError,)
        )
    assert calls == []


@pytest.mark.django_db(transaction=True)
async def test_owner_action_answers_only_the_listed_errors(api_setup):
    org, owner = api_setup["org"], api_setup["owner"]
    session = await _session(api_setup["owned"], harness_id="native", owner=owner)

    async def refused(_call: common.SessionRequest) -> Status[dict[str, str]]:
        raise ConflictError("Session is busy", code="session_busy")

    answer = await common.owner_action(
        _request(owner, org.id), session.id, refused, (ConflictError,)
    )
    assert (answer.status_code, answer.value) == (
        409,
        {"detail": "Session is busy", "code": "session_busy"},
    )

    async def broken(_call: common.SessionRequest) -> Status[dict[str, str]]:
        raise _UnansweredError

    with pytest.raises(_UnansweredError):
        await common.owner_action(
            _request(owner, org.id), session.id, broken, (ConflictError,)
        )


@pytest.mark.django_db(transaction=True)
async def test_owner_action_requires_a_member(api_setup):
    org = api_setup["org"]
    outsider = create_user(f"outsider-{uuid.uuid4().hex[:8]}@example.com", "secret")

    async def action(_call: common.SessionRequest) -> Status[dict[str, str]]:
        raise AssertionError

    # The membership check is not one of the route's answered errors.
    with pytest.raises(NotFoundError, match="Organization"):
        await common.owner_action(
            _request(outsider, org.id), uuid.uuid4(), action, (ValueError,)
        )


async def _session(workspace, *, harness_id: str, owner) -> HarnessSession:
    return await sync_to_async(create_session)(
        workspace, harness_id=harness_id, created_by_id=owner.id
    )
