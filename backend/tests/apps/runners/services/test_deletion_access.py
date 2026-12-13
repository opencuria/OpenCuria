"""Who may request, force and see durable deletions over the service and REST."""

import pytest

from apps.organizations.models import Membership, Organization
from apps.runners.domain.deletion import DeletionTarget
from apps.runners.repositories.deletion import DeletionRepository as Repo
from apps.runners.services.deletion import DeletionService
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.runners.factories import create_workspace
from tests.apps.runners.support.workflows import (
    observe,
    resource,
    superseded,
)

pytestmark = pytest.mark.django_db(transaction=True)


def test_owner_admin_crossorg_auth(runner, user):
    service = DeletionService()
    base = superseded(runner, user)
    Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    assert service.request(
        user, DeletionTarget(runner.organization_id, "image", base.id)
    )["can_cancel"]
    with pytest.raises(AuthenticationError):
        service.preview(user, DeletionTarget(runner.organization_id, "image", base.id))
    base.created_by = None
    base.save(update_fields=["created_by"])
    with pytest.raises(AuthenticationError):
        service.request(user, DeletionTarget(runner.organization_id, "image", base.id))
    Membership.objects.filter(user=user).update(role="admin")
    assert service.request(
        user, DeletionTarget(runner.organization_id, "image", base.id)
    )
    other = Organization.objects.create(name="other", slug="delete-other")
    Membership.objects.create(user=user, organization=other, role="admin")
    with pytest.raises(NotFoundError):
        service.request(user, DeletionTarget(other.id, "image", base.id))


def test_rest_contract_and_owner_force_denial(runner, user):
    import json

    from apps.accounts.models import APIKeyPermission
    from tests.apps.runners.factories import api_client

    base = superseded(runner, user)
    observe(runner, [resource(base)])
    membership = Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    client = api_client(user, runner.organization, [APIKeyPermission.IMAGES_DELETE])
    url = "/api/v1/image-instances/deletions/"
    payload = json.dumps({"target_type": "image", "target_id": str(base.id)})

    def post(path: str, body: str = payload):
        return client.post(url + path, body, content_type="application/json")

    assert post("preview/").status_code == 403
    membership.role = "admin"
    membership.save()
    assert post("preview/").status_code == 200
    response = post("")
    assert response.status_code == 200
    row = response.json()
    assert row["can_cancel"]
    assert row["phase"] == "waiting_inventory"
    assert client.get(url).json()[0]["id"] == row["id"]
    assert post(f"{row['id']}/cancel/", "").json()["phase"] == "cancelled"


def test_deletion_views_name_workspaces_for_their_owner_only(runner, user):
    """Admins review other users' workspaces by owner label, never by name."""
    import json

    from tests.apps.runners.factories import create_member, create_user

    admin = create_member(
        runner.organization,
        create_user(first_name="Ada", last_name="Admin"),
        role="admin",
    )
    create_member(runner.organization, user)
    base = superseded(runner, admin)
    private = create_workspace(
        runner=runner,
        created_by=user,
        name="secret-project",
        status="stopped",
        base_image_instance=base,
    )
    own = create_workspace(
        runner=runner,
        created_by=admin,
        name="admin-box",
        status="stopped",
        base_image_instance=base,
    )
    observe(
        runner,
        [
            resource(base),
            resource(private, [base.runner_ref]),
            resource(own, [base.runner_ref]),
        ],
    )
    service = DeletionService()

    preview = service.preview(
        admin, DeletionTarget(runner.organization_id, "image", base.id)
    )

    names = {w["id"]: w["name"] for w in preview["workspaces"]}
    assert names == {str(private.id): "", str(own.id): "admin-box"}
    labels = {w["id"]: w["owner_label"] for w in preview["workspaces"]}
    assert labels[str(own.id)] == "Ada Admin"
    assert "@" not in labels[str(private.id)]
    # Presentation never changes the structural approval.
    assert (
        preview["fingerprint"]
        == Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))[
            "fingerprint"
        ]
    )
    service.request(admin, DeletionTarget(runner.organization_id, "image", base.id))
    listed = json.dumps(service.list(admin, runner.organization_id), default=str)
    assert "secret-project" not in listed
    assert "admin-box" in listed
