"""Runner storage: bounded scan intake, admin-only views and explicit refreshes."""

import uuid

import pytest

from apps.organizations.models import Membership, Organization
from apps.runners.models.inventory import InventoryRefresh, InventorySnapshot
from apps.runners.services import storage
from apps.runners.services.storage import StorageService, is_bounded_inventory
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.runners.support.workflows import scan

pytestmark = pytest.mark.django_db


def test_storage_admin_authorization(runner, user, organization):
    service = StorageService()
    with pytest.raises(NotFoundError):
        service.detail(user, organization.id, runner.id)
    Membership.objects.create(user=user, organization=organization, role="admin")
    membership = Membership.objects.get(user=user, organization=organization)
    membership.role = "member"
    membership.save()
    with pytest.raises(AuthenticationError):
        service.detail(user, organization.id, runner.id)
    membership.role = "admin"
    membership.save()
    assert service.detail(user, organization.id, runner.id).runner_id == str(runner.id)
    with pytest.raises(NotFoundError):
        service.detail(user, organization.id, uuid.uuid4())


def test_foreign_runner_hidden_from_admin(runner, user, organization):
    other = Organization.objects.create(name="Other", slug="other-storage-test")
    Membership.objects.create(user=user, organization=other, role="admin")
    with pytest.raises(NotFoundError):
        StorageService().detail(user, other.id, runner.id)


@pytest.mark.parametrize(
    "oversize",
    ["resources", "errors", "filesystems", "aliases", "metadata"],
)
def test_oversized_scans_are_rejected(runner, oversize):
    payload = scan(resources=[{"resource_id": "r", "kind": "disk", "managed": True}])
    runtime = payload["runtimes"][0]
    if oversize == "resources":
        runtime["resources"] = [
            {"resource_id": str(i), "kind": "disk", "managed": True}
            for i in range(storage.MAX_INVENTORY_RESOURCES + 1)
        ]
    elif oversize in {"errors", "filesystems"}:
        runtime[oversize] = ["x"] * (storage.MAX_SCAN_NOTES + 1)
    elif oversize == "aliases":
        runtime["resources"][0]["aliases"] = [
            str(i) for i in range(storage.MAX_RESOURCE_REFERENCES + 1)
        ]
    else:
        runtime["resources"][0]["metadata"] = {
            "pad": "x" * storage.MAX_JSON_FIELD_BYTES
        }

    assert not storage.StorageService.record_inventory(
        str(runner.id), runner.sid, payload
    )
    assert InventorySnapshot.objects.count() == 0
    assert storage.StorageService.record_inventory(str(runner.id), runner.sid, scan())


def _resource(**fields: object) -> dict[str, object]:
    return {"resource_id": "r", "kind": "disk", "managed": True, **fields}


def test_scans_at_the_bounds_are_kept():
    payload = scan(
        resources=[
            _resource(
                aliases=["a"] * storage.MAX_RESOURCE_REFERENCES,
                dependencies=["d"] * storage.MAX_RESOURCE_REFERENCES,
                metadata={"pad": "x" * (storage.MAX_JSON_FIELD_BYTES - 20)},
            )
        ]
    )
    payload["runtimes"][0]["errors"] = ["e"] * storage.MAX_SCAN_NOTES
    assert is_bounded_inventory(payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"runtimes": {}},
        {"runtimes": ["not a runtime"]},
        {"runtimes": [{"resources": {}}]},
        {"runtimes": [{"resources": ["not a resource"]}]},
        {"runtimes": [{"resources": [], "errors": "not a list"}]},
        {"runtimes": [{"resources": [_resource(aliases="a")]}]},
        {
            "runtimes": [
                {
                    "resources": [
                        _resource(
                            dependencies=["d"] * (storage.MAX_RESOURCE_REFERENCES + 1)
                        )
                    ]
                }
            ]
        },
        {"runtimes": [{"resources": [_resource(metadata={"set": {1, 2}})]}]},
    ],
)
def test_malformed_or_unserializable_scans_are_refused(payload):
    assert not is_bounded_inventory(payload)


@pytest.mark.django_db(transaction=True)
async def test_a_refresh_is_requested_only_by_an_admin_of_the_runner_organization(
    runner, user, organization
):
    with pytest.raises(NotFoundError):
        await StorageService().refresh(user, organization.id, runner.id)
    assert not await InventoryRefresh.objects.filter(runner=runner).aexists()
    await Membership.objects.acreate(user=user, organization=organization, role="admin")
    await StorageService().refresh(user, organization.id, runner.id)
    assert await InventoryRefresh.objects.filter(runner=runner).aexists()
