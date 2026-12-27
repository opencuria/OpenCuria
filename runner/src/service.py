"""Compose runner managers and shared lifecycle coordination.

The backend owns agent logic; runner managers execute its lifecycle,
terminal, file, desktop, image, git, and harness RPCs.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Protocol, runtime_checkable

import structlog

from src.services.operation_journal import CheckpointHook, Journal, ScrubProofHook

from .config import RunnerSettings
from .runtime.artifacts.manager import RuntimeArtifactManager
from .runtime.base import RuntimeBackend, RuntimeInventory
from .runtime.json_values import JsonObject
from .runtime.recovery import disk_helpers_active
from .services.capture_fence import CaptureFence
from .services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE, CredentialManager
from .services.files import FileManager
from .services.git.service import GitService
from .services.harness_exec import HarnessExecService
from .services.images import ImageManager
from .services.request_store import RequestStore
from .services.sessions.background.manager import BackgroundProcessManager
from .services.sessions.desktop.lease_store import DesktopLeaseStore
from .services.sessions.desktop.manager import DesktopManager
from .services.sessions.streams.intents import StreamIntentStore
from .services.sessions.streams.manager import StreamManager
from .services.sessions.terminals.manager import TerminalManager, TerminalPolicy
from .services.sessions.terminals.store import TerminalStore
from .services.steady_clock import CLOCK
from .services.windows_activation import WindowsActivationService
from .services.workspace_lifecycle import (
    LifecycleServices,
    RemovalVerifier,
    WorkspaceLifecycle,
)
from .services.workspace_registry import LifecycleMark, WorkspaceRegistry
from .services.workspace_targets import WorkspaceTargets

logger = structlog.get_logger(__name__)

#: A workspace's exact runtime identity and its observed state.
Incarnation = tuple[JsonObject, str]
#: A proven terminal outcome: event and result.
Outcome = tuple[str, JsonObject]

#: Image sizes copied from a published resource into its terminal result.
_GIB = 1024**3


@runtime_checkable
class IncarnationSource(Protocol):
    """A runtime that inspects one workspace's exact identity directly."""

    async def workspace_incarnation(
        self, workspace_id: str
    ) -> tuple[dict[str, object], str] | None:
        """Return the workspace's identity and state, ``None`` when unproven."""
        ...


@runtime_checkable
class PublicationRecovery(Protocol):
    """A runtime that cleans an interrupted image publication's staging."""

    async def recover_image_publication(self, identity: JsonObject) -> None:
        """Clean the journal attempt's attested staging resources."""
        ...


@runtime_checkable
class BuildRecovery(Protocol):
    """A runtime that removes an interrupted build's temporary guests."""

    async def recover_interrupted_build(self, operation_id: str) -> None:
        """Remove the interrupted operation's temporary guests."""
        ...


@runtime_checkable
class CaptureRecovery(Protocol):
    """A runtime that removes an interrupted capture's generalize copy."""

    async def recover_interrupted_capture(self, operation_id: str) -> None:
        """Remove the interrupted capture's copy."""
        ...


@runtime_checkable
class WorkspaceQuiescer(Protocol):
    """A runtime that stops an exact interrupted guest."""

    async def quiesce_interrupted_workspace(self, instance_id: str) -> str:
        """Stop the guest; return its resulting allocation state."""
        ...


def _resources(snapshot: JsonObject) -> list[JsonObject]:
    """Return every resource of every runtime scan in an inventory snapshot."""
    return [
        resource
        for scan in snapshot.get("runtimes", [])
        for resource in scan.get("resources", [])
    ]


def _publication_matches(identity: JsonObject, meta: JsonObject) -> bool:
    """Whether a published resource belongs to the interrupted operation."""
    image = meta.get("image_instance_id")
    capture = identity.get("failure_event") == "image_instance:failed"
    target = identity.get("workspace_id") if capture else image
    if (
        meta.get("operation_id") != identity.get("operation_id")
        or image != identity.get("image_instance_id")
        or target != identity.get("target")
    ):
        return False
    if capture and meta.get("instance_id") != identity.get("workspace_id"):
        return False
    image_path = identity.get("image_path")
    return not image_path or meta.get("image_path") == image_path


def _size_details(resource: JsonObject) -> JsonObject:
    """Return the published image's virtual size and minimum disk size."""
    meta = resource["metadata"]
    size = meta.get("virtual_size_bytes") or resource.get("virtual_bytes")
    floor = meta.get("min_disk_size_gb")
    if floor is None and isinstance(size, int):
        floor = (size + _GIB - 1) // _GIB
    details: JsonObject = {}
    if size is not None:
        details["virtual_size_bytes"] = size
    if floor is not None:
        details["min_disk_size_gb"] = floor
    return details


def _checkpoint_outcome(
    identity: JsonObject, proof: JsonObject, state: str
) -> Outcome | None:
    """Prove a workspace outcome from an incarnation-bound checkpoint."""
    if proof.get("operation_id") != identity.get("operation_id"):
        return None
    if (
        proof.get("initialized")
        and state == "running"
        and identity.get("failure_event") == "workspace:error"
    ):
        return proof.get("event", "workspace:created"), {
            **identity,
            "credentials_present": proof.get("credentials_present"),
            "execution_finished": True,
            "outcome_known": True,
        }
    if proof.get("event") in {"scrubbed", "workspace:stopped"} and state in {
        "exited",
        "stopped",
    }:
        return "workspace:stopped", {
            **identity,
            "credentials_present": False,
            "execution_finished": True,
            "outcome_known": True,
        }
    return None


def _proof_applies(proof: JsonObject | None, state: str) -> bool:
    """Whether a checkpoint proves credential presence in the observed state."""
    if not proof:
        return False
    if proof.get("state") == state:
        return True
    return proof.get("event") == "scrubbed" and state in {"exited", "stopped"}


class WorkspaceService:
    """Wire canonical managers to one registry and shared runtime."""

    def __init__(self, runtime: RuntimeBackend, settings: RunnerSettings) -> None:
        self.journal: Journal | None = None
        self.requests: RequestStore | None = None
        self._runtime = runtime
        self._settings = settings
        self.registry = WorkspaceRegistry(runtime, settings)
        get_cached = self.registry.get_cached
        get_runtime = self.registry.get_runtime
        self.credentials = CredentialManager(
            sync_timeout=settings.credential_sync_timeout
        )
        targets = WorkspaceTargets(get_cached, get_runtime)
        self.terminal_manager = TerminalManager(
            targets,
            self.registry.evict,
            WORKSPACE_CREDENTIAL_ENV_FILE,
            policy=TerminalPolicy(
                detached_timeout=settings.terminal_detached_timeout,
                idle_timeout=settings.terminal_idle_timeout,
                max_per_workspace=settings.terminal_max_per_workspace,
            ),
        )
        self.images = ImageManager(
            runtime,
            get_cached,
            self.registry,
            self.credentials.inject_workspace_credentials,
        )
        self.images.lifecycle_context = self.registry.lifecycle
        self.streams = StreamManager(targets, runtime=runtime)
        self.background = BackgroundProcessManager(
            targets, WORKSPACE_CREDENTIAL_ENV_FILE
        )
        self.files = FileManager(targets)
        self.harness = HarnessExecService(targets, WORKSPACE_CREDENTIAL_ENV_FILE)
        self.git = GitService(get_cached, get_runtime)
        self.desktop = DesktopManager(get_cached, get_runtime)
        self.windows_activation = WindowsActivationService(get_cached, get_runtime)
        self.lifecycle = WorkspaceLifecycle(
            self.registry,
            runtime,
            LifecycleServices(
                credentials=self.credentials,
                background=self.background,
                streams=self.streams,
                desktop=self.desktop,
            ),
        )
        self.lifecycle.partial_workspace_identity = self.partial_workspace_identity
        self.registry.process_heartbeat = self.background.heartbeat_processes
        self.registry.desktop_manager = self.desktop
        self.capture_fence = CaptureFence(self.registry)
        self.runtime_artifacts = RuntimeArtifactManager(
            get_cached, get_runtime, settings.state_dir
        )
        for manager in (
            self.images,
            self.terminal_manager,
            self.streams,
            self.background,
            self.files,
            self.harness,
            self.git,
            self.desktop,
            self.lifecycle,
            self.runtime_artifacts,
        ):
            manager.capture_fence = self.capture_fence

    def configure_operation_persistence(
        self,
        journal: Journal,
        *,
        checkpoint: CheckpointHook,
        scrub_proof: ScrubProofHook,
    ) -> None:
        """Attach the application-owned journal and evidence to lifecycle effects."""
        if self.journal is not None and self.journal is not journal:
            raise RuntimeError("Workspace persistence is already configured")
        self.journal = journal
        self.lifecycle.checkpoint_hook = checkpoint
        self.lifecycle.scrub_proof_hook = scrub_proof
        self.images.scrub_proof_hook = scrub_proof
        self.images.checkpoint_hook = checkpoint

    async def prepare_host(self) -> None:
        """Make the host ready and learn which guests it has; raises if it is not."""
        await asyncio.to_thread(self.runtime_artifacts.remove_partial_downloads)
        await self._runtime.prepare_host()
        await self.registry.sync_from_runtime()

    def stop_inspections(self) -> None:
        """End a running inventory soon; hashing large images takes minutes."""
        self._runtime.stop_inspections()

    async def inventory_for_runner(self) -> JsonObject:
        """Collect the QEMU storage inventory with explicit completeness."""
        marks = self.registry.lifecycle_marks()
        try:
            scan = await self._runtime.inventory()
        except Exception:
            # A failed scan is reported as incomplete evidence.
            logger.warning("runtime_inventory_failed", exc_info=True)
            scan = RuntimeInventory(errors=["Runtime unavailable"])
        if self.journal:
            for resource in scan.resources:
                workspace_id = resource.metadata.get("workspace_id")
                if resource.kind != "workspace" or not isinstance(workspace_id, str):
                    continue
                try:
                    workspace_uuid = uuid.UUID(workspace_id)
                except ValueError:
                    continue
                await self._observe_workspace_state(
                    workspace_uuid,
                    resource.state,
                    marks.get(workspace_uuid, LifecycleMark()),
                )
        snapshots = [asdict(scan)]
        return {
            "schema_version": 1,
            "runtimes": snapshots,
            "complete": all(snapshot["complete"] for snapshot in snapshots),
        }

    async def _observe_workspace_state(
        self, workspace_id: uuid.UUID, state: str, mark: LifecycleMark
    ) -> None:
        """Do not revoke newer scrub evidence with a stale running observation."""
        journal = self.journal
        if journal is None or not self.registry.observation_current(workspace_id, mark):
            return
        # Queue immediately after the epoch check. Journal's FIFO IO admission
        # orders this before checkpoints from any lifecycle starting afterwards.
        await journal.call(journal.observe_workspace, str(workspace_id), state)

    async def _scanned_incarnation(self, workspace_id: str) -> Incarnation | None:
        """Find the workspace's exact identity in a complete inventory scan."""
        scan = asdict(await self._runtime.inventory())
        if not scan["complete"]:
            return None
        matches: list[Incarnation] = [
            (
                {
                    "runtime": "qemu",
                    "resource_id": resource["resource_id"],
                    "dependencies": sorted(resource["dependencies"]),
                    "metadata": resource["metadata"],
                },
                resource["state"],
            )
            for resource in scan["resources"]
            if resource["kind"] == "workspace"
            and resource["metadata"].get("workspace_id") == workspace_id
        ]
        return matches[0] if len(matches) == 1 else None

    async def workspace_incarnation(self, workspace_id: str) -> Incarnation | None:
        """Read exact current resource identity for durable checkpoint validation."""
        workspace_uuid = uuid.UUID(workspace_id)
        mark = self.registry.lifecycle_mark(workspace_uuid)
        runtime = self._runtime
        result: Incarnation | None
        if isinstance(runtime, IncarnationSource):
            result = await runtime.workspace_incarnation(workspace_id)
        else:
            result = await self._scanned_incarnation(workspace_id)
        if result and self.journal:
            await self._observe_workspace_state(workspace_uuid, result[1], mark)
        return result

    async def _checkpoint_evidence(self, identity: JsonObject) -> Outcome | None:
        """Prove a workspace outcome from its incarnation-bound checkpoint."""
        workspace_id = identity.get("workspace_id")
        if not workspace_id or not self.journal:
            return None
        observed = await self.workspace_incarnation(workspace_id)
        if not observed:
            return None
        proof = await self.journal.call(self.journal.proof, workspace_id, observed[0])
        return _checkpoint_outcome(identity, proof, observed[1]) if proof else None

    async def publication_evidence(self, identity: JsonObject) -> Outcome | None:
        """Prove publication or an incarnation-bound init/scrub checkpoint."""
        proven = await self._checkpoint_evidence(identity)
        if proven is not None:
            return proven
        snapshot = await self.inventory_for_runner()
        for scan in snapshot["runtimes"]:
            if not scan["complete"]:
                continue
            for resource in scan["resources"]:
                if _publication_matches(identity, resource["metadata"]):
                    published = await self._published_outcome(identity, resource)
                    if published is not None:
                        return published
        return None

    async def _published_outcome(
        self, identity: JsonObject, resource: JsonObject
    ) -> Outcome | None:
        """Return the outcome a matching published resource proves, if any."""
        meta = resource["metadata"]
        failure = identity.get("failure_event")
        if failure == "image:build_failed":
            await self._recover_image_publication(identity)
            return "image:built", {
                **identity,
                "image_path": meta.get("image_path", ""),
                **_size_details(resource),
            }
        if failure == "image_instance:failed" and meta.get("credential_clean") is True:
            await self._recover_image_publication(identity)
            return "image_instance:created", {
                **identity,
                "image_ref": meta.get("image_instance_id"),
                "name": meta["name"],
                "created_at": meta["created_at"],
                "size_bytes": meta["size_bytes"],
                **_size_details(resource),
            }
        return None

    async def _recover_image_publication(self, identity: JsonObject) -> None:
        """Join publication effects before cleaning exact journal-owned staging."""
        runtime = self._runtime
        if not isinstance(runtime, PublicationRecovery):
            return
        if await asyncio.to_thread(disk_helpers_active):
            raise RuntimeError("Image publication helpers have not finished")
        await runtime.recover_image_publication(identity)

    async def recover_interrupted_operation(self, identity: JsonObject) -> str | None:
        """Quiesce exact interrupted guests without replaying initialization.

        Preserved workspace disks retain unknown credential cleanliness. Stopping
        the exact guest prevents remote cloud-init/git/credential shell commands
        outliving the execution fence. Only disposable build guests are removed.
        """
        runtime = self._runtime
        failure = identity.get("failure_event")
        if failure in {"image:build_failed", "image_instance:failed"}:
            await self._recover_image_publication(identity)
        if failure == "image:build_failed":
            if isinstance(runtime, BuildRecovery):
                await runtime.recover_interrupted_build(identity["operation_id"])
            return None
        if failure not in {"workspace:error", "image_instance:failed"}:
            return None
        if identity.get("command") == "task:inject_credentials":
            # Its script ended with the connection. The guest's work goes on.
            return None
        operation_id = identity.get("operation_id")
        if (
            failure == "image_instance:failed"
            and operation_id
            and isinstance(runtime, CaptureRecovery)
        ):
            # A capture may have left its disposable generalize copy.
            await runtime.recover_interrupted_capture(operation_id)
        workspace_id = identity.get("workspace_id")
        if workspace_id and isinstance(runtime, WorkspaceQuiescer):
            return await runtime.quiesce_interrupted_workspace(workspace_id)
        return None

    async def partial_workspace_identity(self, workspace_id: uuid.UUID) -> str | None:
        """Recover a partial allocation only from durable exact create ownership."""
        journal = self.journal
        runtime = self._runtime
        if (
            journal is None
            or not isinstance(runtime, WorkspaceQuiescer)
            or not await journal.call(
                journal.owns_workspace_allocation, str(workspace_id)
            )
        ):
            return None
        state = await runtime.quiesce_interrupted_workspace(str(workspace_id))
        if state not in {"partial", "stopped"}:
            return None
        return str(workspace_id)

    async def _credential_proof(self, workspace_id: str, state: str) -> bool | None:
        """Return credential presence proven for the observed state, if any."""
        if self.journal is None:
            return None
        observed = await self.workspace_incarnation(workspace_id)
        if observed is None or observed[1] != state:
            return None
        proof = await self.journal.call(self.journal.proof, workspace_id, observed[0])
        if proof is None or proof.get("state") != state:
            return None
        present = proof.get("credentials_present")
        return present if isinstance(present, bool) else None

    async def operation_workspace_evidence(
        self, identity: JsonObject, snapshot: JsonObject
    ) -> JsonObject:
        """Report physical target state without treating cache as credential proof."""
        result: JsonObject = {"workspace_status": "unknown"}
        if snapshot.get("complete") is not True:
            return result
        workspace_id = identity.get("workspace_id") or identity.get("target")
        if not isinstance(workspace_id, str):
            return result
        try:
            uuid.UUID(workspace_id)
        except ValueError:
            return result
        matches = [
            resource
            for resource in _resources(snapshot)
            if resource.get("kind") == "workspace"
            and resource.get("metadata", {}).get("workspace_id") == workspace_id
        ]
        runtime = self._runtime
        if not matches:
            if isinstance(runtime, RemovalVerifier) and await runtime.workspace_removed(
                workspace_id
            ):
                result["workspace_status"] = "absent"
            return result
        state = matches[0].get("state") if len(matches) == 1 else None
        if state not in {"running", "exited", "stopped"}:
            return result
        result["workspace_status"] = "running" if state == "running" else "stopped"
        present = await self._credential_proof(workspace_id, state)
        if present is not None:
            result["credentials_present"] = present
        return result

    async def refresh_credential_presence(self) -> None:
        """Adopt journal-proven credential presence for unchanged cached guests.

        A proof applies only to the exact incarnation it was checkpointed for,
        and only while no lifecycle operation replaced or touched the entry.
        This runs with every heartbeat, so only workspaces that can still adopt
        a proof are inspected: that spawns ``qemu-img`` for each of their disks.
        """
        journal = self.journal
        if journal is None:
            return
        for workspace_id, info in self.registry.cached_workspaces().items():
            mark = self.registry.lifecycle_mark(workspace_id)
            if info.credentials_present is not None:
                # Lifecycle operations keep a known presence up to date; only a
                # boot they did not cause still revokes stopped evidence.
                if info.status == "running":
                    await self._observe_workspace_state(workspace_id, info.status, mark)
                continue
            if not await journal.call(journal.has_checkpoint, str(workspace_id)):
                continue
            observed = await self.workspace_incarnation(str(workspace_id))
            if not observed or self.registry.find_cached(workspace_id) is not info:
                continue
            incarnation, state = observed
            proof = await journal.call(journal.proof, str(workspace_id), incarnation)
            unchanged = self.registry.find_cached(
                workspace_id
            ) is info and self.registry.observation_current(workspace_id, mark)
            if unchanged and proof and _proof_applies(proof, state):
                info.credentials_present = proof.get("credentials_present")

    async def recover_desktop_sessions_from_runtime(self) -> None:
        """Reconcile unfinished desktop owners with bounded workers."""
        workspace_ids = [
            workspace_id
            for workspace_id in await self.desktop.maintenance_workspace_ids()
            if self.registry.workspace_exists(workspace_id)
        ]
        await self.run_desktop_workers(workspace_ids, self.desktop.maintain_workspace)

    async def run_desktop_workers(
        self,
        workspace_ids: list[uuid.UUID],
        operation: Callable[[uuid.UUID], Awaitable[None]],
    ) -> None:
        """Run bounded, owned workers; cancel and join every worker on exit."""
        pending = iter(workspace_ids)

        async def worker() -> None:
            for workspace_id in pending:
                await self._maintain_desktop(operation, workspace_id)

        workers = [
            asyncio.create_task(worker())
            for _ in range(
                min(len(workspace_ids), max(1, self._settings.desktop_lease_workers))
            )
        ]
        try:
            await asyncio.gather(*workers)
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _maintain_desktop(
        self, operation: Callable[[uuid.UUID], Awaitable[None]], workspace_id: uuid.UUID
    ) -> None:
        """Run one bounded maintenance; a failure is logged, the worker goes on."""
        try:
            await asyncio.wait_for(
                operation(workspace_id), self._settings.desktop_lease_timeout
            )
        except Exception:
            logger.warning(
                "desktop_maintenance_unconfirmed",
                workspace_id=str(workspace_id),
                exc_info=True,
            )

    def configure_state(self, state_dir: str, epoch: str) -> None:
        """Wire what outlives the process, after the journal's writer lock is held."""
        CLOCK.go_on(state_dir)
        self.requests = self.harness.requests = RequestStore(state_dir)
        self.terminal_manager.store = TerminalStore(state_dir)
        store = DesktopLeaseStore(state_dir)
        self.streams.intent_store = StreamIntentStore(state_dir)
        self.streams.lease_store = store
        self.streams.epoch = epoch
        self.desktop.configure_leases(store, epoch, self.streams.close_owner_streams)
        self.registry.desktop_manager = self.desktop
