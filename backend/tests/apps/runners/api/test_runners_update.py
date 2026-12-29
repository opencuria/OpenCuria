"""Runner updates over REST: who sees them, who starts them and what it answers."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.runners.api import runners as runners_api
from apps.runners.models.runners import Runner
from apps.runners.services.composition import get_runner_service
from tests.apps.runners.factories import (
    api_client,
    create_member,
    create_org,
    create_runner,
    create_user,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(runners_api)
RUNNERS = [APIKeyPermission.RUNNERS_READ, APIKeyPermission.RUNNERS_WRITE]
READY: dict[str, Any] = {
    "version": "1.43",
    "capabilities": ["requests.replay", "runner.update", "streams.resume"],
    "process_epoch": "process-1",
}
OFFER = {
    "available": "1.44",
    "state": "",
    "target": None,
    "reason": None,
    "too_old": False,
    "can_update": True,
    "auto_update": False,
}


@pytest.fixture(autouse=True)
def _version(settings) -> None:
    settings.OPENCURIA_VERSION = "1.44"


@pytest.fixture
def ready(organization) -> Runner:
    """An organization's runner that is behind and updates itself."""
    return create_runner(organization, last_heartbeat_at=timezone.now(), **READY)


@pytest.fixture
def shared() -> Runner:
    """The same, of the instance."""
    return create_runner(instance=True, last_heartbeat_at=timezone.now(), **READY)


@pytest.fixture
def root(organization):
    """An instance admin who is a plain member of the organization."""
    return create_member(organization, create_user("root", is_superuser=True))


@pytest.fixture(autouse=True)
def call(monkeypatch) -> AsyncMock:
    """Replace only the connection to the runner."""
    call = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(get_runner_service().runner_transport, "call_runner", call)
    return call


def listed(user, organization) -> dict[str, dict[str, Any]]:
    response = api_client(user, organization, RUNNERS).get("/api/v1/runners/")
    assert response.status_code == 200, response.content
    return {row["id"]: row for row in response.json()}


def update(user, organization, runner: Runner, permissions=RUNNERS) -> Any:
    return api_client(user, organization, permissions).post(
        f"/api/v1/runners/{runner.id}/update/"
    )


def test_only_those_who_manage_a_runner_see_its_update(
    ready, shared, admin, colleague, root, organization
) -> None:
    ids = (str(ready.id), str(shared.id))
    seen = {
        name: [listed(user, organization)[each]["update"] for each in ids]
        for name, user in (("admin", admin), ("member", colleague), ("root", root))
    }
    assert seen == {
        "admin": [OFFER, None],
        "member": [None, None],
        "root": [None, OFFER],
    }
    # The version alone is no secret of the admins.
    assert listed(colleague, organization)[ids[0]]["version"] == "1.43"


def test_a_runner_that_never_told_its_version_has_none(
    runner, admin, organization
) -> None:
    row = listed(admin, organization)[str(runner.id)]
    assert row["version"] is None
    assert (row["update"]["available"], row["update"]["too_old"]) == (None, False)
    # LEGACY(runner-without-capabilities): it registered and told none.
    Runner.objects.filter(pk=runner.pk).update(process_epoch="process-1")
    row = listed(admin, organization)[str(runner.id)]
    assert row["version"] is None
    assert row["update"] == {
        **OFFER,
        "too_old": True,
        "can_update": False,
    }


def test_whoever_manages_a_runner_updates_it(
    ready, shared, admin, root, organization, call
) -> None:
    for user, runner in ((admin, ready), (root, shared)):
        response = update(user, organization, runner)
        assert response.status_code == 202, response.content
        assert response.json()["id"] == str(runner.id)
        assert response.json()["update"] == {
            **OFFER,
            "state": "preparing",
            "target": "1.44",
            "can_update": False,
        }
        assert update(user, organization, runner).status_code == 202
    assert [asked.args[0].id for asked in call.await_args_list] == [ready.id, shared.id]
    assert {asked.args[2]["version"] for asked in call.await_args_list} == {"1.44"}


def test_nobody_else_starts_an_update(
    ready, shared, admin, colleague, root, organization, call
) -> None:
    foreign = create_org()
    foreign_admin = create_member(foreign, role=MembershipRole.ADMIN)
    answers = {
        "member": update(colleague, organization, ready).status_code,
        "member of the instance": update(colleague, organization, shared).status_code,
        "org admin at the instance": update(admin, organization, shared).status_code,
        "instance admin at the org": update(root, organization, ready).status_code,
        "another organization": update(foreign_admin, foreign, ready).status_code,
        "no member": update(foreign_admin, organization, ready).status_code,
        "read only key": update(admin, organization, ready, RUNNERS[:1]).status_code,
    }
    assert answers == {
        "member": 403,
        "member of the instance": 403,
        "org admin at the instance": 403,
        "instance admin at the org": 403,
        "another organization": 404,
        "no member": 404,
        "read only key": 403,
    }
    call.assert_not_awaited()


@pytest.mark.parametrize(
    ("fields", "answer", "code"),
    [
        ({"version": "1.44"}, {"ok": True}, "runner_up_to_date"),
        ({"capabilities": []}, {"ok": True}, "runner_update_unsupported"),
        ({"status": "offline", "sid": ""}, {"ok": True}, "runner_offline"),
        ({}, {"ok": False, "error": "The disk is full"}, "runner_update_refused"),
    ],
)
def test_an_update_that_does_not_begin_says_why(
    ready, admin, organization, call, fields, answer, code
) -> None:
    Runner.objects.filter(pk=ready.pk).update(**fields)
    call.return_value = answer
    response = update(admin, organization, ready)
    assert (response.status_code, response.json()["code"]) == (409, code)
    if answer.get("error"):
        assert response.json()["detail"] == "The disk is full"
    assert listed(admin, organization)[str(ready.id)]["update"]["state"] == ""


def test_the_automatic_update_is_a_setting_of_those_who_manage_the_runner(
    ready, admin, colleague, organization
) -> None:
    def patch(user, body: Mapping[str, object]) -> Any:
        return api_client(user, organization, RUNNERS).patch(
            f"/api/v1/runners/{ready.id}/",
            data=json.dumps(body),
            content_type="application/json",
        )

    assert patch(colleague, {"auto_update": True}).status_code == 403
    response = patch(admin, {"auto_update": True})
    assert response.status_code == 200, response.content
    assert response.json()["update"] == {**OFFER, "auto_update": True}
    # Other settings leave it alone, and a client may send all it knows.
    for body in ({"qemu_max_vcpus": 4}, {"auto_update": None}):
        assert patch(admin, body).json()["update"]["auto_update"] is True
    assert patch(admin, {"auto_update": False}).json()["update"] == OFFER
