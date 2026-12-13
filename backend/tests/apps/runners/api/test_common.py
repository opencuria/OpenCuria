"""Shared runners REST helpers: error answers and the owner-scoped workspace lookup."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from ninja.errors import AuthenticationError as NinjaAuthenticationError

from apps.runners.api.common import (
    get_owned_workspace,
    get_owned_workspace_async,
    require_org_membership_async,
    service_error,
    validation_error,
)
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from tests.apps.runners.factories import (
    create_org,
    create_runner,
    create_user,
    create_workspace,
)


def _request(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (AuthenticationError("No access"), 403, "authentication_error"),
        (NotFoundError("Workspace", "w1"), 404, "not_found"),
        (ConflictError("Busy", code="busy"), 409, "busy"),
        (RunnerOfflineError("r1"), 409, "conflict"),
        (WorkspaceStateError("Stopped"), 409, "conflict"),
    ],
)
def test_service_errors_answer_with_their_status_and_own_code(error, status, code):
    answer = service_error(error)
    assert answer.status_code == status
    assert (answer.value.detail, answer.value.code) == (error.message, code)


def test_refused_input_answers_400_with_the_message():
    answer = validation_error(ValueError("Width must be an even number."))
    assert answer.status_code == 400
    assert answer.value.detail == "Width must be an even number."
    assert answer.value.code == "validation_error"


@pytest.mark.django_db
def test_the_owner_gets_their_workspace(owner, organization, workspace):
    found = get_owned_workspace(_request(owner), organization.id, workspace.id)
    assert found.id == workspace.id


@pytest.mark.django_db
@pytest.mark.parametrize("caller", ["admin", "colleague"])
def test_other_members_do_not_see_the_workspace(
    request, organization, workspace, caller
):
    member = request.getfixturevalue(caller)
    with pytest.raises(NotFoundError, match=f"Workspace '{workspace.id}' not found"):
        get_owned_workspace(_request(member), organization.id, workspace.id)


@pytest.mark.django_db
def test_a_workspace_of_another_organization_reads_as_missing(owner, organization):
    elsewhere = create_workspace(
        runner=create_runner(create_org("elsewhere")), created_by=owner
    )
    with pytest.raises(NotFoundError, match=f"Workspace '{elsewhere.id}' not found"):
        get_owned_workspace(_request(owner), organization.id, elsewhere.id)


@pytest.mark.django_db
def test_an_unknown_workspace_names_only_the_requested_id(owner, organization):
    missing = uuid.uuid4()
    with pytest.raises(NotFoundError) as caught:
        get_owned_workspace(_request(owner), organization.id, missing)
    assert caught.value.message == f"Workspace '{missing}' not found"
    assert caught.value.__suppress_context__


def test_a_request_without_an_account_is_refused():
    with pytest.raises(NinjaAuthenticationError):
        get_owned_workspace(_request(AnonymousUser()), uuid.uuid4(), uuid.uuid4())


@pytest.mark.django_db(transaction=True)
async def test_async_lookup_and_membership_check(owner, organization, workspace):
    found = await get_owned_workspace_async(
        _request(owner), organization.id, workspace.id
    )
    assert found.id == workspace.id
    await require_org_membership_async(_request(owner), organization.id)
    stranger = create_user("stranger")
    with pytest.raises(NotFoundError, match="Organization"):
        await require_org_membership_async(_request(stranger), organization.id)
