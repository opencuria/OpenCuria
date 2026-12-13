"""Admission of managed process streams: owner, lease and guest identity."""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from typing import Protocol, TypedDict, TypeGuard

from src.runtime.agent_env import ProcessProfile
from src.runtime.guest_paths import guest_temp_path
from src.runtime.json_values import JsonObject, is_dict

from .intents import StreamIntent

#: Persistent guest root; close tombstones must survive runner/guest restart.
STREAM_CONTROL_ROOT = "/var/lib/opencuria/streams"
_OWNER_KINDS = frozenset({"mcp", "computeruse", "agent"})
_LIVE_STATES = frozenset({"reserved", "held"})
_OWNER_FIELD_MAX = 128
_PROFILES: dict[str, ProcessProfile] = {"agent": "agent", "helper": "helper"}


class StreamOwner(TypedDict):
    """The desktop lease that owns a managed stream."""

    lease_id: str
    epoch: str


class OwnerLeases(Protocol):
    """The desktop lease ledger, read when a managed stream is admitted."""

    async def get(self, lease_id: str, /) -> JsonObject | None:
        """Return the lease row, including ended tombstones."""
        ...


def _owner_field(value: object) -> TypeGuard[str]:
    """Whether *value* is a non-empty, bounded owner identifier."""
    return isinstance(value, str) and 0 < len(value) <= _OWNER_FIELD_MAX


def stream_owner(raw: object) -> StreamOwner:
    """Validate an untrusted owner: exactly a lease id and an epoch."""
    if not is_dict(raw) or set(raw) != {"lease_id", "epoch"}:
        raise ValueError("Invalid stream owner")
    lease_id, epoch = raw["lease_id"], raw["epoch"]
    if not (_owner_field(lease_id) and _owner_field(epoch)):
        raise ValueError("Invalid stream owner")
    return {"lease_id": lease_id, "epoch": epoch}


def process_profile(
    raw: object, *, managed: bool, env: dict[str, str]
) -> ProcessProfile | None:
    """Validate a requested isolation profile (agent or credential-free helper)."""
    if raw is None:
        return None
    profile = _PROFILES.get(raw) if isinstance(raw, str) else None
    if profile is None:
        raise ValueError("Invalid process profile")
    if not managed:
        raise ValueError("Process profiles require a managed owner")
    if profile == "helper" and env:
        raise ValueError("Helper processes require an empty environment")
    return profile


@dataclass(frozen=True)
class StreamBinding:
    """The workspace instance, owner and connection one managed stream binds."""

    workspace_id: uuid.UUID
    instance_id: str
    connection_id: str
    owner: StreamOwner

    @property
    def control_path(self) -> str:
        """Guest control directory, hashed from validated identity only.

        A caller-selected guest path is never accepted.
        """
        identity = "\0".join(
            (
                str(self.workspace_id),
                self.instance_id,
                self.owner["lease_id"],
                self.owner["epoch"],
                self.connection_id,
            )
        )
        return f"{STREAM_CONTROL_ROOT}/{hashlib.sha256(identity.encode()).hexdigest()}"

    @property
    def isolated_home(self) -> str:
        """Temporary guest home of an isolated agent or helper process."""
        seed = (
            f"{self.workspace_id}:{self.owner['lease_id']}:"
            f"{self.owner['epoch']}:{self.connection_id}"
        )
        digest = hashlib.sha256(seed.encode()).hexdigest()[:32]
        return guest_temp_path(f"opencuria-agent-home-{digest}")

    def intent(self) -> StreamIntent:
        """Return the durable association committed before the launch."""
        return {
            "connection_id": self.connection_id,
            "workspace_id": str(self.workspace_id),
            "instance_id": self.instance_id,
            "lease_id": self.owner["lease_id"],
            "epoch": self.owner["epoch"],
            "control_path": self.control_path,
            "state": "starting",
        }


def _lease_binds(lease: JsonObject, binding: StreamBinding) -> bool:
    """Whether a lease row is a live owner lease of exactly this binding."""
    return (
        lease["kind"] in _OWNER_KINDS
        and lease["state"] in _LIVE_STATES
        and lease["epoch"] == binding.owner["epoch"]
        and str(lease["workspace_id"]) == str(binding.workspace_id)
        and lease["instance_id"] == binding.instance_id
    )


def lease_live(
    lease: JsonObject | None, binding: StreamBinding
) -> TypeGuard[JsonObject]:
    """Whether *lease* still binds the stream and has not expired."""
    if not lease:
        return False
    expires_at = lease.get("expires_at")
    return (
        isinstance(expires_at, (int, float))
        and expires_at > time.time()
        and _lease_binds(lease, binding)
    )


def lease_admits(
    lease: JsonObject | None, binding: StreamBinding, runner_epoch: str | None
) -> TypeGuard[JsonObject]:
    """Whether *lease* admits a new stream: live and of this runner's epoch."""
    return runner_epoch in (None, binding.owner["epoch"]) and lease_live(lease, binding)
