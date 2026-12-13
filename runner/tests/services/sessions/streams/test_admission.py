"""Managed stream admission: owners, profiles, guest paths and live leases."""

from __future__ import annotations

import hashlib
import time
import uuid

import pytest

from src.runtime.json_values import JsonObject
from src.services.sessions.streams.admission import (
    STREAM_CONTROL_ROOT,
    StreamBinding,
    StreamOwner,
    lease_admits,
    lease_live,
    process_profile,
    stream_owner,
)

WORKSPACE = uuid.UUID(int=71)
OWNER: StreamOwner = {"lease_id": "lease-1", "epoch": "epoch-1"}
BINDING = StreamBinding(WORKSPACE, "instance-1", "conn-1", OWNER)


def _lease(**changes: object) -> JsonObject:
    lease: JsonObject = {
        "kind": "agent",
        "state": "held",
        "epoch": "epoch-1",
        "workspace_id": WORKSPACE,
        "instance_id": "instance-1",
        "expires_at": time.time() + 60,
    }
    return {**lease, **changes}


def test_an_owner_is_exactly_a_bounded_lease_id_and_epoch() -> None:
    assert stream_owner({"epoch": "e", "lease_id": "l" * 128}) == {
        "lease_id": "l" * 128,
        "epoch": "e",
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        ["lease", "epoch"],
        {"lease_id": "l"},
        {**OWNER, "extra": "x"},
        {"lease_id": "", "epoch": "e"},
        {"lease_id": "l", "epoch": "e" * 129},
        {"lease_id": 1, "epoch": "e"},
    ],
)
def test_other_owners_are_refused(raw: object) -> None:
    with pytest.raises(ValueError, match="Invalid stream owner"):
        stream_owner(raw)


def test_profiles_are_optional_and_need_a_managed_owner() -> None:
    assert process_profile(None, managed=False, env={"A": "1"}) is None
    assert process_profile("agent", managed=True, env={"A": "1"}) == "agent"
    assert process_profile("helper", managed=True, env={}) == "helper"


@pytest.mark.parametrize(
    ("raw", "managed", "env", "message"),
    [
        ("unknown", True, {}, "Invalid process profile"),
        (1, True, {}, "Invalid process profile"),
        ("agent", False, {}, "Process profiles require a managed owner"),
        ("helper", True, {"A": "1"}, "Helper processes require an empty environment"),
    ],
)
def test_profile_misuse_is_refused(raw, managed, env, message) -> None:
    with pytest.raises(ValueError, match=message):
        process_profile(raw, managed=managed, env=env)


def test_guest_paths_derive_from_the_validated_identity_only() -> None:
    identity = f"{WORKSPACE}\0instance-1\0lease-1\0epoch-1\0conn-1"
    other = StreamBinding(WORKSPACE, "instance-1", "conn-2", OWNER)

    assert BINDING.control_path == (
        f"{STREAM_CONTROL_ROOT}/{hashlib.sha256(identity.encode()).hexdigest()}"
    )
    assert other.control_path != BINDING.control_path
    assert BINDING.isolated_home.rsplit("/", 1)[1].startswith("opencuria-agent-home-")
    assert len(BINDING.isolated_home.rsplit("-", 1)[1]) == 32
    assert other.isolated_home != BINDING.isolated_home


def test_the_intent_records_the_binding_before_launch() -> None:
    assert BINDING.intent() == {
        "connection_id": "conn-1",
        "workspace_id": str(WORKSPACE),
        "instance_id": "instance-1",
        "lease_id": "lease-1",
        "epoch": "epoch-1",
        "control_path": BINDING.control_path,
        "state": "starting",
    }


@pytest.mark.parametrize("kind", ["mcp", "computeruse", "agent"])
@pytest.mark.parametrize("state", ["reserved", "held"])
def test_live_owner_leases_of_this_binding_admit(kind: str, state: str) -> None:
    lease = _lease(kind=kind, state=state, workspace_id=str(WORKSPACE))

    assert lease_live(lease, BINDING)
    assert lease_admits(lease, BINDING, "epoch-1")
    assert lease_admits(lease, BINDING, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "viewer"},
        {"state": "ended"},
        {"epoch": "epoch-2"},
        {"workspace_id": uuid.UUID(int=72)},
        {"instance_id": "instance-2"},
        {"expires_at": time.time() - 1},
        {"expires_at": "never"},
        {"expires_at": None},
    ],
)
def test_leases_that_do_not_bind_or_expired_are_not_live(changes) -> None:
    lease = _lease(**changes)

    assert not lease_live(lease, BINDING)
    assert not lease_admits(lease, BINDING, None)


def test_a_missing_lease_or_another_runner_epoch_admits_nothing() -> None:
    assert not lease_live(None, BINDING)
    assert not lease_live({}, BINDING)
    assert lease_live(_lease(), BINDING)
    assert not lease_admits(_lease(), BINDING, "runner-epoch-2")
