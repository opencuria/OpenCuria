"""App session tokens and the grants they give for the app's workspace."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from asgiref.sync import sync_to_async

from apps.gateway.services.backends import BackendError, BackendGrant
from apps.mobile_apps.models import App
from apps.mobile_apps.services import backends
from apps.mobile_apps.services.backends import AppBackendService
from common.exceptions import ConflictError, NotFoundError
from tests.apps.gateway.backend_fixtures import FakeRunners
from tests.apps.mobile_apps.conftest import AppWorld, build_world


def make_app(world: AppWorld, *, workspace=True) -> App:
    return App.objects.create(
        organization=world.org,
        owner=world.owner,
        workspace=world.workspace if workspace else None,
        slug=f"todo-{uuid.uuid4().hex[:6]}",
        name="Todo",
    )


def service_for(runners: FakeRunners) -> AppBackendService:
    return AppBackendService(runners=lambda: runners)


def claims_for(world: AppWorld, app: App) -> backends.SessionClaims:
    return backends.SessionClaims(
        app_id=app.id, organization_id=world.org.id, owner_id=world.owner.id
    )


def test_session_round_trip_is_bound_to_the_app(app_world):
    app = make_app(app_world)
    service = service_for(FakeRunners())
    session = service.issue_session(
        app.id, organization_id=app_world.org.id, owner_id=app_world.owner.id
    )
    assert session.path == f"/ws/app-backends/{app.id}"
    claims = service.verify_session(session.token, str(app.id))
    assert claims == claims_for(app_world, app)

    with pytest.raises(BackendError) as foreign:
        service.verify_session(session.token, str(uuid.uuid4()))
    assert foreign.value.status == 401
    for forged in ("", "nope", session.token[:-2] + "xx"):
        with pytest.raises(BackendError):
            service.verify_session(forged, str(app.id))


def test_expired_sessions_are_refused(app_world, monkeypatch):
    app = make_app(app_world)
    service = service_for(FakeRunners())
    token = service.issue_session(
        app.id, organization_id=app_world.org.id, owner_id=app_world.owner.id
    ).token
    monkeypatch.setattr(backends, "SESSION_TTL", timedelta(seconds=-1))
    with pytest.raises(BackendError, match="Open the app from OpenCuria"):
        service.verify_session(token, str(app.id))


def test_sessions_need_an_own_app_with_a_workspace(app_world):
    service = service_for(FakeRunners())
    with pytest.raises(NotFoundError):
        service.issue_session(
            make_app(app_world).id,
            organization_id=app_world.org.id,
            owner_id=app_world.stranger.id,
        )
    with pytest.raises(ConflictError):
        service.issue_session(
            make_app(app_world, workspace=False).id,
            organization_id=app_world.org.id,
            owner_id=app_world.owner.id,
        )


@pytest.mark.django_db(transaction=True)
async def test_valid_sessions_grant_the_apps_workspace():
    world = await sync_to_async(build_world)()
    app = await sync_to_async(make_app)(world)
    service = service_for(FakeRunners())
    token = await sync_to_async(service.issue_session)(
        app.id, organization_id=world.org.id, owner_id=world.owner.id
    )

    grant = await service.grant(token.token, str(app.id))

    assert grant == BackendGrant(
        workspace_id=world.workspace.id,
        organization_id=world.org.id,
        owner_id=world.owner.id,
    )
    with pytest.raises(BackendError) as invalid:
        await service.grant("forged", str(app.id))
    assert invalid.value.status == 401


@pytest.mark.django_db(transaction=True)
async def test_deleted_apps_and_orphaned_apps_grant_nothing():
    world = await sync_to_async(build_world)()
    app = await sync_to_async(make_app)(world)
    service = service_for(FakeRunners())
    token = await sync_to_async(service.issue_session)(
        app.id, organization_id=world.org.id, owner_id=world.owner.id
    )
    await sync_to_async(App.objects.filter(id=app.id).update)(workspace=None)
    with pytest.raises(BackendError) as orphaned:
        await service.grant(token.token, str(app.id))
    assert orphaned.value.code == "backend_workspace_not_found"

    await sync_to_async(App.objects.filter(id=app.id).delete)()
    with pytest.raises(BackendError) as gone:
        await service.grant(token.token, str(app.id))
    assert gone.value.code == "backend_app_not_found"
