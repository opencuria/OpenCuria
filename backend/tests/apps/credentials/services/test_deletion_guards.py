"""Tests for the deletion guards other apps contribute to credentials."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator

import pytest
from pydantic import ValidationError

from apps.credentials.enums import CredentialType
from apps.credentials.models import Credential, CredentialService
from apps.credentials.services.deletion_guards import (
    collect_deletion_blockers,
    credential_deletion_requested,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

Guard = Callable[..., object]


@pytest.fixture
def credential() -> Credential:
    service = CredentialService.objects.create(
        name="Token", slug="guarded-token", credential_type=CredentialType.ENV
    )
    return Credential.objects.create(
        user=create_user("guards@example.com"),
        service=service,
        name="Token",
        encrypted_value="x",
    )


@pytest.fixture
def connect() -> Iterator[Callable[[Guard], None]]:
    """Connect guards for one test and disconnect them afterwards."""
    uids: list[str] = []

    def add(guard: Guard) -> None:
        uid = f"test-guard-{len(uids)}"
        credential_deletion_requested.connect(guard, weak=False, dispatch_uid=uid)
        uids.append(uid)

    yield add
    for uid in uids:
        credential_deletion_requested.disconnect(dispatch_uid=uid)


def test_an_unused_credential_has_no_blockers(credential: Credential) -> None:
    """The installed guards report nothing for a credential no plugin needs."""
    assert collect_deletion_blockers(credential, org_id=uuid.uuid4()) == []


def test_blockers_of_every_guard_are_collected(
    credential: Credential, connect: Callable[[Guard], None]
) -> None:
    """Each guard sees the credential and organization; answers are joined."""
    org_id = uuid.uuid4()
    seen: list[tuple[uuid.UUID, uuid.UUID]] = []

    def first(credential: Credential, org_id: uuid.UUID, **_: object) -> object:
        seen.append((credential.id, org_id))
        return [{"workspace_id": "w1", "plugin_id": "p1", "key": "token"}]

    def second(**_: object) -> object:
        return [
            {"workspace_id": "w2", "plugin_id": "p2", "key": "ssh", "extra": "meta"}
        ]

    connect(first)
    connect(second)

    blockers = collect_deletion_blockers(credential, org_id=org_id)

    assert seen == [(credential.id, org_id)]
    assert [(b["workspace_id"], b["key"]) for b in blockers] == [
        ("w1", "token"),
        ("w2", "ssh"),
    ]


@pytest.mark.parametrize("answer", [None, "w1", [{"workspace_id": "w1"}]])
def test_a_malformed_guard_answer_blocks_the_deletion(
    credential: Credential, connect: Callable[[Guard], None], answer: object
) -> None:
    """An answer that is not a list of blockers fails instead of allowing."""
    connect(lambda **_: answer)

    with pytest.raises(ValidationError):
        collect_deletion_blockers(credential, org_id=uuid.uuid4())


def test_a_failing_guard_blocks_the_deletion(
    credential: Credential, connect: Callable[[Guard], None]
) -> None:
    """Guard errors propagate."""

    def failing(**_: object) -> object:
        raise RuntimeError("guard unavailable")

    connect(failing)

    with pytest.raises(RuntimeError, match="guard unavailable"):
        collect_deletion_blockers(credential, org_id=uuid.uuid4())
