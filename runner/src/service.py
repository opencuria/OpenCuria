"""Compose runner managers and shared lifecycle coordination.

The backend owns agent logic; runner managers execute its lifecycle,
terminal, file, desktop, image, git, and harness RPCs.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from functools import partial

import structlog

from src.services.operation_journal import Journal

from .config import RunnerSettings
from .runtime.artifacts.manager import RuntimeArtifactManager
from .runtime.base import RuntimeBackend
from .runtime.recovery import disk_helpers_active
from .services.capture_fence import CaptureFence
from .services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE, CredentialManager
from .services.files import FileManager
from .services.git.service import GitService
from .services.harness_exec import HarnessExecService
from .services.images import ImageManager
from .services.sessions.background.manager import BackgroundProcessManager
from .services.sessions.desktop.lease_store import DesktopLeaseStore
from .services.sessions.desktop.manager import DesktopManager
from .services.sessions.streams.intents import StreamIntentStore
from .services.sessions.streams.manager import StreamManager
from .services.sessions.terminals import TerminalManager
from .services.windows_activation import WindowsActivationService
from .services.workspace_helpers import sanitize_exec_workdir
from .services.workspace_lifecycle import WorkspaceLifecycle
from .services.workspace_registry import LifecycleMark, WorkspaceRegistry

logger = structlog.get_logger(__name__)

#: Persist readiness/scrub evidence for a workspace at a lifecycle boundary.
CheckpointHook = Callable[[uuid.UUID, bool | None, str], Awaitable[None]]
#: Prove that a stopped workspace's disk was scrubbed of credentials.
ScrubProofHook = Callable[[uuid.UUID], Awaitable[bool]]


class WorkspaceService:
    """Wire canonical managers to one registry and shared runtime."""

    def __init__(self, runtime: RuntimeBackend, settings: RunnerSettings) -> None:
        self.journal: Journal | None = None
        self._runtime = runtime
        self._settings = settings
        self.registry = WorkspaceRegistry(runtime, settings)
        get_cached = self.registry.get_cached
        get_runtime = self.registry.get_runtime
        self.credentials = CredentialManager(
            sync_timeout=settings.credential_sync_timeout
        )
        self.terminal_manager = TerminalManager(
            runtime,
            get_cached,
            get_runtime,
            self.registry.evict,
            WORKSPACE_CREDENTIAL_ENV_FILE,
            lease_timeout=settings.terminal_lease_timeout,
            idle_timeout=settings.terminal_idle_timeout,
            max_per_workspace=settings.terminal_max_per_workspace,
        )
        self.images = ImageManager(
            runtime,
            get_cached,
            get_runtime,
            store_workspace=self.registry.register_new_workspace,
            discard_workspace=self.registry.discard_reservation,
            credentials_injector=self.credentials.inject_workspace_credentials,
        )
        self.images.lifecycle_context = self.registry.lifecycle
        self.streams = StreamManager(
            runtime, get_cached, get_runtime, sanitize_exec_workdir
        )
        self.background = BackgroundProcessManager(
            runtime,
            get_cached,
            get_runtime,
            sanitize_exec_workdir,
            WORKSPACE_CREDENTIAL_ENV_FILE,
        )
        self.files = FileManager(runtime, get_cached, get_runtime)
        self.harness = HarnessExecService(
            runtime,
            get_cached,
            get_runtime,
            sanitize_exec_workdir,
            WORKSPACE_CREDENTIAL_ENV_FILE,
        )
        self.git = GitService(get_cached, get_runtime)
        self.desktop = DesktopManager(runtime, get_cached, get_runtime)
        self.windows_activation = WindowsActivationService(get_cached, get_runtime)
        self.lifecycle = WorkspaceLifecycle(
            self.registry,
            runtime,
            self.credentials,
            self.harness.exec_harness_command,
            self.background,
            self.streams,
            self.desktop,
            repo_clone_timeout=settings.workspace_repo_clone_timeout,
        )
        self.lifecycle.partial_workspace_identity = self.partial_workspace_identity
        self.registry.desktop_sessions = self.desktop._desktop_sessions
        self.registry.background_entries = self.background._background_processes
        self.registry.background_statuses = partial(
            self.background._background_statuses, tolerate_errors=True
        )
        self.registry.desktop_live = self.desktop._is_desktop_session_live
        self.registry.desktop_manager = self.desktop
        self.capture_fence = CaptureFence(self.registry)
        self.runtime_artifacts = RuntimeArtifactManager(
            runtime, get_cached, get_runtime, settings.state_dir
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
            self.windows_activation,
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

    async def inventory_for_runner(self) -> dict:
        """Collect the QEMU storage inventory with explicit completeness."""
        from dataclasses import asdict

        from .runtime.base import RuntimeInventory

        snapshots = []
        runtime = self._runtime
        marks = self.registry.lifecycle_marks()
        try:
            scan = await runtime.inventory()
        except Exception:  # noqa: BLE001 -- failed scan is incomplete evidence
            scan = RuntimeInventory(errors=["Runtime unavailable"])
        if self.journal:
            for resource in scan.resources:
                workspace_id = resource.metadata.get("workspace_id")
                if resource.kind == "workspace" and workspace_id:
                    try:
                        workspace_uuid = uuid.UUID(workspace_id)
                    except ValueError:
                        continue
                    await self._observe_workspace_state(
                        workspace_uuid,
                        resource.state,
                        marks.get(workspace_uuid, LifecycleMark()),
                    )
        snapshots.append(asdict(scan))
        return {
            "schema_version": 1,
            "runtimes": snapshots,
            "complete": all(s["complete"] for s in snapshots),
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

    async def workspace_incarnation(self, workspace_id: str) -> tuple[dict, str] | None:
        """Read exact current resource identity for durable checkpoint validation."""
        from dataclasses import asdict

        matches = []
        runtime = self._runtime
        workspace_uuid = uuid.UUID(workspace_id)
        mark = self.registry.lifecycle_mark(workspace_uuid)
        inspect_source = getattr(runtime, "workspace_incarnation", None)
        if inspect_source is not None:
            result = await inspect_source(workspace_id)
            if result and self.journal:
                await self._observe_workspace_state(workspace_uuid, result[1], mark)
            return result
        scan = asdict(await runtime.inventory())
        if not scan["complete"]:
            return None
        for resource in scan["resources"]:
            if (
                resource["kind"] == "workspace"
                and resource["metadata"].get("workspace_id") == workspace_id
            ):
                matches.append(
                    (
                        {
                            "runtime": "qemu",
                            "resource_id": resource["resource_id"],
                            "dependencies": sorted(resource["dependencies"]),
                            "metadata": resource["metadata"],
                        },
                        resource["state"],
                    )
                )
        result = matches[0] if len(matches) == 1 else None
        if result and self.journal:
            await self._observe_workspace_state(workspace_uuid, result[1], mark)
        return result

    async def publication_evidence(self, identity: dict) -> tuple[str, dict] | None:
        """Prove publication or an incarnation-bound init/scrub checkpoint."""
        if identity.get("workspace_id") and self.journal:
            observed = await self.workspace_incarnation(identity["workspace_id"])
            proof = (
                await self.journal.call(
                    self.journal.proof, identity["workspace_id"], observed[0]
                )
                if observed
                else None
            )
            if proof and proof.get("operation_id") == identity.get("operation_id"):
                if (
                    proof.get("initialized")
                    and observed[1] == "running"
                    and identity.get("failure_event") == "workspace:error"
                ):
                    return proof.get("event", "workspace:created"), {
                        **identity,
                        "credentials_present": proof.get("credentials_present"),
                        "execution_finished": True,
                        "outcome_known": True,
                    }
                if proof.get("event") in {"scrubbed", "workspace:stopped"} and observed[
                    1
                ] in {"exited", "stopped"}:
                    return "workspace:stopped", {
                        **identity,
                        "credentials_present": False,
                        "execution_finished": True,
                        "outcome_known": True,
                    }
        snapshot = await self.inventory_for_runner()
        for scan in snapshot["runtimes"]:
            if not scan["complete"]:
                continue
            for resource in scan["resources"]:
                meta = resource["metadata"]
                op = meta.get("operation_id")
                image = meta.get("image_instance_id")
                failure = identity.get("failure_event")
                capture = failure == "image_instance:failed"
                target = identity.get("workspace_id") if capture else image
                if (
                    op != identity.get("operation_id")
                    or image != identity.get("image_instance_id")
                    or target != identity.get("target")
                    or (
                        capture
                        and meta.get("instance_id") != identity.get("workspace_id")
                    )
                ):
                    continue
                if (identity.get("image_path")) and (
                    meta.get("image_path") != identity["image_path"]
                ):
                    continue
                size = meta.get("virtual_size_bytes") or resource.get("virtual_bytes")
                floor = meta.get("min_disk_size_gb")
                if floor is None and isinstance(size, int):
                    floor = (size + 1024**3 - 1) // 1024**3
                size_details = {
                    **({"virtual_size_bytes": size} if size is not None else {}),
                    **({"min_disk_size_gb": floor} if floor is not None else {}),
                }
                if failure == "image:build_failed":
                    await self._recover_image_publication(identity)
                    return "image:built", {
                        **identity,
                        "image_path": meta.get("image_path", ""),
                        **size_details,
                    }
                if (
                    failure == "image_instance:failed"
                    and meta.get("credential_clean") is True
                ):
                    await self._recover_image_publication(identity)
                    return "image_instance:created", {
                        **identity,
                        "image_ref": image,
                        "name": meta["name"],
                        "created_at": meta["created_at"],
                        "size_bytes": meta["size_bytes"],
                        **size_details,
                    }
        return None

    async def _recover_image_publication(self, identity: dict) -> None:
        """Join publication effects before cleaning exact journal-owned staging."""
        recover = getattr(self._runtime, "recover_image_publication", None)
        if recover is None:
            return
        if await asyncio.to_thread(disk_helpers_active):
            raise RuntimeError("Image publication helpers have not finished")
        await recover(identity)

    async def recover_interrupted_operation(self, identity: dict) -> str | None:
        """Quiesce exact interrupted guests without replaying initialization.

        Preserved workspace disks retain unknown credential cleanliness. Stopping
        the exact guest prevents remote cloud-init/git/credential shell commands
        outliving the execution fence. Only disposable build guests are removed.
        """
        failure = identity.get("failure_event")
        if failure in {"image:build_failed", "image_instance:failed"}:
            await self._recover_image_publication(identity)
        if failure == "image:build_failed":
            recover = getattr(self._runtime, "recover_interrupted_build", None)
            if recover is not None:
                await recover(identity["operation_id"])
        elif failure in {"workspace:error", "image_instance:failed"}:
            if failure == "image_instance:failed":
                # A capture may have left its disposable generalize copy.
                recover_copy = getattr(
                    self._runtime, "recover_interrupted_capture", None
                )
                if recover_copy is not None and identity.get("operation_id"):
                    await recover_copy(identity["operation_id"])
            workspace_id = identity.get("workspace_id")
            recover = getattr(self._runtime, "quiesce_interrupted_workspace", None)
            if workspace_id and recover is not None:
                return await recover(workspace_id)
        return None

    async def partial_workspace_identity(self, workspace_id: uuid.UUID) -> str | None:
        """Recover a partial allocation only from durable exact create ownership."""
        journal = self.journal
        recover = getattr(self._runtime, "quiesce_interrupted_workspace", None)
        if (
            journal is None
            or recover is None
            or not await journal.call(
                journal.owns_workspace_allocation, str(workspace_id)
            )
        ):
            return None
        if await recover(str(workspace_id)) not in {"partial", "stopped"}:
            return None
        return str(workspace_id)

    async def operation_workspace_evidence(
        self, identity: dict, snapshot: dict
    ) -> dict[str, object]:
        """Report physical target state without treating cache as credential proof."""
        result: dict[str, object] = {"workspace_status": "unknown"}
        if snapshot.get("complete") is not True:
            return result
        workspace_id = identity.get("workspace_id") or identity.get("target")
        try:
            uuid.UUID(workspace_id)
        except (ValueError, TypeError, AttributeError):
            return result
        matches = [
            resource
            for scan in snapshot.get("runtimes", [])
            for resource in scan.get("resources", [])
            if resource.get("kind") == "workspace"
            and resource.get("metadata", {}).get("workspace_id") == workspace_id
        ]
        if not matches:
            removed = getattr(self._runtime, "workspace_removed", None)
            if removed is not None and await removed(workspace_id):
                result["workspace_status"] = "absent"
            return result
        if len(matches) != 1:
            return result
        state = matches[0].get("state")
        if state not in {"running", "exited", "stopped"}:
            return result
        result["workspace_status"] = "running" if state == "running" else "stopped"
        if self.journal is not None:
            observed = await self.workspace_incarnation(workspace_id)
            proof = (
                await self.journal.call(self.journal.proof, workspace_id, observed[0])
                if observed is not None and observed[1] == state
                else None
            )
            if proof is not None and proof.get("state") == state:
                present = proof.get("credentials_present")
                if isinstance(present, bool):
                    result["credentials_present"] = present
        return result

    async def refresh_credential_presence(self) -> None:
        """Adopt journal-proven credential presence for unchanged cached guests.

        A proof applies only to the exact incarnation it was checkpointed for,
        and only while no lifecycle operation replaced or touched the entry.
        """
        journal = self.journal
        if journal is None:
            return
        for workspace_id, info in self.registry.cached_workspaces().items():
            mark = self.registry.lifecycle_mark(workspace_id)
            observed = await self.workspace_incarnation(str(workspace_id))
            if not observed or self.registry.find_cached(workspace_id) is not info:
                continue
            incarnation, state = observed
            proof = await journal.call(journal.proof, str(workspace_id), incarnation)
            if (
                self.registry.find_cached(workspace_id) is info
                and self.registry.observation_current(workspace_id, mark)
                and proof
                and (
                    proof.get("state") == state
                    or (
                        proof.get("event") == "scrubbed"
                        and state in {"exited", "stopped"}
                    )
                )
            ):
                info.credentials_present = proof.get("credentials_present")

    async def recover_desktop_sessions_from_runtime(self) -> None:
        """Reconcile desktops from live runtime state with bounded workers."""
        await self.run_desktop_workers(
            list(self.registry.cached_workspaces()), self.desktop.maintain_workspace
        )

    async def run_desktop_workers(
        self,
        workspace_ids: list[uuid.UUID],
        operation: Callable[[uuid.UUID], Awaitable[None]],
    ) -> None:
        """Run bounded, owned workers; cancel and join every worker on exit."""
        pending = iter(workspace_ids)

        async def worker() -> None:
            for workspace_id in pending:
                try:
                    await asyncio.wait_for(
                        operation(workspace_id), self._settings.desktop_lease_timeout
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning(
                        "desktop_maintenance_unconfirmed",
                        workspace_id=str(workspace_id),
                        exc_info=True,
                    )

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

    def configure_desktop_leases(self, state_dir: str, epoch: str) -> None:
        """Wire durable ownership after the transport acquires its writer lock."""
        store = DesktopLeaseStore(state_dir)
        self.streams.intent_store = StreamIntentStore(state_dir)
        self.streams.lease_store = store
        self.streams.epoch = epoch
        self.desktop.configure_leases(store, epoch, self.streams.close_owner_streams)
        self.registry.desktop_manager = self.desktop
