"""What a journaled record says to the backend."""

from __future__ import annotations

import pytest

from src.operations.records import foreign_effects, result_payload
from src.runtime.json_values import JsonObject
from tests.support.logs import rendered_logs


def _disk(path: str, *based_on: str, managed: bool = False) -> JsonObject:
    return {
        "resource_id": path,
        "kind": "disk",
        "managed": managed,
        "dependencies": list(based_on),
    }


#: Disks of somebody else, one of them based on a disk of the runner.
DISKS = [
    _disk("/srv/own.qcow2", "/srv/base.qcow2"),
    _disk("/srv/base.qcow2", "/srv/own.qcow2"),
    _disk("/srv/overlay.qcow2", "/srv/middle.qcow2"),
    _disk("/srv/middle.qcow2", "/managed/image.qcow2"),
    _disk("/managed/image.qcow2", managed=True),
]


@pytest.mark.parametrize(
    ("state", "disk", "may_write"),
    [
        ("running", "/managed/image.qcow2", True),
        ("running", "/srv/overlay.qcow2", True),
        ("paused", "/srv/overlay.qcow2", True),
        ("unknown", "/srv/overlay.qcow2", True),
        ("running", "/srv/not-inspected.qcow2", True),
        ("stopped", "/managed/image.qcow2", False),
        ("running", "/srv/own.qcow2", False),
        ("running", None, False),
    ],
)
def test_only_a_live_guest_that_reaches_the_storage_may_write_to_it(
    state: str, disk: str | None, *, may_write: bool
) -> None:
    """Other guests on the host never keep an interrupted operation open."""
    guest = {
        "resource_id": "foreign-domain:other",
        "kind": "foreign_reference",
        "state": state,
        "dependencies": [disk] if disk else [],
    }
    snapshot = {"runtimes": [{"resources": [guest, *DISKS]}]}
    assert foreign_effects(snapshot) is may_write
    assert foreign_effects({"runtimes": [{"resources": DISKS}, {}]}) is False


def test_an_off_contract_record_is_logged_without_its_values():
    with rendered_logs() as output:
        payload = result_payload(
            "workspace:created",
            {"operation_id": "broken", "diff": "sk-live-SECRET-TOKEN-123"},
        )

    assert payload is None
    text = output.getvalue()
    assert "operation_result_off_contract" in text
    assert "PayloadContractError" in text
    assert "SECRET-TOKEN" not in text
