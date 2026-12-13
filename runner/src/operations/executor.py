"""Crash-safe lifecycle execution and terminal replay around the journal."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import PayloadContractError, conform, json_object
from src.runtime.base import TEMPORARY_GUEST_PREFIXES
from src.runtime.json_values import JsonObject
from src.runtime.recovery import RecoveryConflictError, disk_helpers_active
from src.services.operation_journal import Journal, OperationRecord

from .commands import CommandHandler, CommandResult
from .context import active_operation

logger = structlog.get_logger(__name__)

TERMINAL = {
    "workspace:created",
    "workspace:stopped",
    "workspace:resumed",
    "workspace:updated",
    "workspace:removed",
    "workspace:credentials_injected",
    "workspace:error",
    "image:built",
    "image:build_failed",
    "image_instance:created",
    "image_instance:failed",
    "image_instance:deleted",
    "image_instance:delete_failed",
}
#: Durable lifecycle commands of the realtime contract (calls answered with an ack).
COMMANDS = (
    protocol.TASK_CREATE_WORKSPACE,
    protocol.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
    protocol.TASK_STOP_WORKSPACE,
    protocol.TASK_RESUME_WORKSPACE,
    protocol.TASK_UPDATE_WORKSPACE,
    protocol.TASK_REMOVE_WORKSPACE,
    protocol.TASK_INJECT_CREDENTIALS,
    protocol.TASK_BUILD_IMAGE,
    protocol.TASK_CREATE_IMAGE_INSTANCE,
    protocol.TASK_DELETE_IMAGE_INSTANCE,
)
#: Identity fields an operation is bound to while it executes.
_BINDING_FIELDS = (
    "task_id",
    "operation_id",
    "attempt",
    "target",
    "runner_id",
    "workspace_id",
    "build_job_id",
    "image_instance_id",
    "image_path",
)
#: Fields that must match the recorded identity exactly.
_IDENTITY_FIELDS = ("runner_id", "attempt", "target")
#: Commands retried after a retryable failure on a freshly observed guest.
_RETRIED_COMMANDS = {
    "task:resume_workspace",
    "task:stop_workspace",
    "task:remove_workspace",
}
#: Publications whose unfinished record still needs effect recovery.
_PUBLICATION_FAILURES = {"image:build_failed", "image_instance:failed"}
#: Workspace outcomes the executor checkpoints when the lifecycle does not.
_CHECKPOINTED_EVENTS = {"workspace:created", "workspace:stopped", "workspace:resumed"}
_INTERRUPTED_ERROR = "Operation interrupted; resources preserved for retry"

#: A proven terminal outcome of an interrupted operation: event and result.
Outcome = tuple[str, JsonObject]
#: Prove an interrupted operation's outcome from published evidence.
Reconciler = Callable[[JsonObject], Awaitable["Outcome | None"]]


@runtime_checkable
class InventoryObserver(Protocol):
    """Collects the runtime inventory with explicit completeness."""

    async def inventory_for_runner(self) -> JsonObject:
        """Return the inventory snapshot."""
        ...


@runtime_checkable
class IncarnationObserver(Protocol):
    """Reads one workspace's exact runtime identity."""

    async def workspace_incarnation(
        self, workspace_id: str
    ) -> tuple[JsonObject, str] | None:
        """Return the identity and observed state, ``None`` when unproven."""
        ...


@runtime_checkable
class InterruptionRecovery(Protocol):
    """Quiesces the effects an interrupted operation may have left."""

    async def recover_interrupted_operation(self, identity: JsonObject) -> str | None:
        """Quiesce the exact interrupted guests."""
        ...


@runtime_checkable
class WorkspaceEvidenceObserver(Protocol):
    """Reports the physical state of an operation's target workspace."""

    async def operation_workspace_evidence(
        self, identity: JsonObject, snapshot: JsonObject
    ) -> JsonObject:
        """Return the target's status and proven credential presence."""
        ...


@runtime_checkable
class PublicationEvidence(Protocol):
    """Proves an interrupted operation's outcome from published evidence."""

    async def publication_evidence(self, identity: JsonObject) -> Outcome | None:
        """Return the proven outcome, if any."""
        ...


def _result_payload(event: str, data: JsonObject) -> protocol.OperationResult | None:
    """Return a journaled outcome as its contract payload, ``None`` if off-contract.

    The backend drops off-contract payloads, so such a record is logged and
    skipped instead of blocking the delivery of the others.
    """
    try:
        return conform(protocol.OPERATION_RESULT, {"event": event, "data": data})
    except PayloadContractError:
        logger.warning(
            "operation_result_off_contract",
            operation_id=data.get("operation_id"),
            exc_info=True,
        )
        return None


def _public_identity(identity: JsonObject) -> JsonObject:
    """Return an identity without its internal failure event."""
    return {k: v for k, v in identity.items() if k != "failure_event"}


def _interrupted(identity: JsonObject) -> JsonObject:
    """Return the terminal result of an interrupted, never-proven operation."""
    return {
        **identity,
        "error": _INTERRUPTED_ERROR,
        "diagnostic_code": "interrupted",
        "outcome_known": False,
        "execution_finished": True,
    }


def _unfinished_publication(record: OperationRecord | None) -> bool:
    """Whether a publication's record never reached a terminal result."""
    return bool(
        record
        and record[2] is None
        and record[0].get("failure_event") in _PUBLICATION_FAILURES
    )


def _outcome_unknown(record: OperationRecord | None) -> bool:
    """Whether the record's terminal result left the outcome unknown."""
    return bool(record and record[2] and record[2].get("outcome_known") is False)


def _foreign_effects(snapshot: JsonObject) -> bool:
    """Whether live foreign references may still write to managed storage."""
    return any(
        resource.get("kind") == "foreign_reference"
        and resource.get("state") in {"running", "unknown"}
        for scan in snapshot.get("runtimes", [])
        for resource in scan.get("resources", [])
    )


def _terminal_response(response: JsonObject, record: OperationRecord) -> JsonObject:
    """Answer an inspection with the operation's journaled terminal result."""
    result = record[2]
    if not result:
        return response
    return {
        **response,
        "status": "terminal",
        "execution_finished": result.get("execution_finished", False),
        "outcome_known": result.get("outcome_known", "error" not in result),
        "event": record[1],
        "result": result,
    }


class OperationExecutor:
    """Persist command admission and terminal outcomes around a service port.

    The ``observer`` (the workspace service) contributes optional evidence
    capabilities; each is used only when it provides that capability.
    """

    def __init__(
        self,
        journal: Journal,
        commands: CommandHandler,
        emit: protocol.RunnerToBackendEventEmitter,
        *,
        observer: object = None,
        is_connected: Callable[[], bool] = lambda: True,
    ) -> None:
        self.observer = observer
        self.reconciler: Reconciler | None = (
            observer.publication_evidence
            if isinstance(observer, PublicationEvidence)
            else None
        )
        self._recovered = False
        self.commands = commands
        self.journal = journal
        self.emit = emit
        self.is_connected = is_connected
        self.running: dict[str, asyncio.Task[JsonObject | None]] = {}
        self._bindings: dict[str, JsonObject] = {}
        self._unresolved = dict(journal.unfinished())
        self._admissions: set[asyncio.Task[JsonObject | None]] = set()
        self._admission_lock = asyncio.Lock()
        self._recovery_lock = asyncio.Lock()
        self._execution_epoch = 0
        self._closing = False

    def _live_build_guests(
        self, snapshot: JsonObject, *, inspected_operation: str | None = None
    ) -> bool:
        """Find temporary guests which may still execute orphaned image scripts."""
        owned = {
            f"{prefix}{op_id}{suffix}"
            for op_id in self.running
            if op_id != inspected_operation
            for prefix, suffix in (
                ("image-build-", ""),
                ("image-build-", "-base"),
                ("image-capture-", ""),
            )
        }
        return any(
            resource.get("kind") == "workspace"
            and resource.get("metadata", {})
            .get("workspace_id", "")
            .startswith(TEMPORARY_GUEST_PREFIXES)
            and resource.get("state") not in {"exited", "stopped", "removed"}
            and resource.get("metadata", {}).get("workspace_id") not in owned
            for runtime in snapshot.get("runtimes", [])
            for resource in runtime.get("resources", [])
        )

    async def _build_guests_quiescent(self, operation_id: str | None = None) -> bool:
        """Require complete observation before sealing an interrupted build."""
        if not isinstance(self.observer, InventoryObserver):
            return True
        snapshot = await self.observer.inventory_for_runner()
        return snapshot.get("complete") is True and not self._live_build_guests(
            snapshot, inspected_operation=operation_id
        )

    async def acknowledge(self, data: JsonObject) -> None:
        """Commit backend receipt without blocking transport health on fsync."""
        await self.journal.call(self.journal.acknowledge, data)

    async def drain(self) -> None:
        """Fence new deliveries and join admitted work before runner shutdown."""
        self._closing = True
        if self._admissions:
            await asyncio.gather(*self._admissions, return_exceptions=True)
        if self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)

    def _target_running(self, target: str | None) -> bool:
        """Do not make unrelated long-running builds block target recovery."""
        return any(
            operation_id in self.running and binding.get("target") == target
            for operation_id, binding in self._bindings.items()
        )

    async def seal(self, data: JsonObject) -> JsonObject:
        """Fence a never-delivered identity before releasing its backend fence."""
        evidence = await self.inspect(data)
        if evidence.get(
            "diagnostic_code"
        ) != "identity_not_recorded" or not evidence.get("quiescent"):
            return evidence
        identity = {
            k: data[k] for k in ("operation_id", "runner_id", "attempt", "target")
        }
        # Inventory awaited runtime IO. Recheck admission under its mutex before
        # turning that observation into a permanent delayed-delivery fence.
        async with self._admission_lock:
            if (
                self._target_running(data.get("target"))
                or evidence.get("execution_epoch") != self._execution_epoch
            ):
                return {**evidence, "quiescent": False, "execution_finished": False}
            await self.journal.call(self.journal.seal, identity)
        return await self.inspect(data)

    async def inspect_request(self, data: JsonObject) -> None:
        """Reply-event variant for the independent backend recovery worker."""
        evidence = await self.inspect(data)
        if (
            evidence.get("diagnostic_code") == "identity_not_recorded"
            and evidence.get("quiescent") is True
        ):
            # A delayed delivery must never execute after recovery releases the
            # backend fence. seal() repeats inspection and admission-epoch checks.
            evidence = await self.seal(data)
        await self.emit(
            protocol.OPERATION_INSPECTION,
            conform(protocol.OPERATION_INSPECTION, evidence),
        )

    async def _recover_for_inspection(
        self, response: JsonObject, record: OperationRecord | None, identity: JsonObject
    ) -> JsonObject | None:
        """Quiesce interrupted effects first; return a blocking answer if any."""
        unfinished = _unfinished_publication(record)
        recoverable = identity.get("failure_event") is not None and (
            unfinished or _outcome_unknown(record)
        )
        if not recoverable:
            return None
        if await asyncio.to_thread(disk_helpers_active):
            return {
                **response,
                "identity": _public_identity(identity),
                "diagnostic_code": "disk_helpers_active",
            }
        if isinstance(self.observer, InterruptionRecovery):
            try:
                await self.observer.recover_interrupted_operation(identity)
            except RecoveryConflictError as error:
                return self._recovery_blocked(response, identity, error)
        return None

    async def _inventory_evidence(
        self, response: JsonObject, identity: JsonObject
    ) -> None:
        """Add the inventory, quiescence and target evidence to *response*."""
        observer = self.observer
        if not isinstance(observer, InventoryObserver):
            return
        epoch = self._execution_epoch
        snapshot = await observer.inventory_for_runner()
        response["inspected_at"] = datetime.now(timezone.utc).isoformat()
        response["inventory"] = snapshot
        # Orphan conversion/build helper processes are live effects too.
        helpers = await asyncio.to_thread(disk_helpers_active)
        response["quiescent"] = (
            snapshot.get("complete") is True
            and not helpers
            and not _foreign_effects(snapshot)
            and not self._live_build_guests(snapshot)
            and not self._target_running(identity.get("target"))
            and epoch == self._execution_epoch
        )
        response["execution_epoch"] = epoch
        if isinstance(observer, WorkspaceEvidenceObserver):
            response.update(
                await observer.operation_workspace_evidence(identity, snapshot)
            )
        if epoch != self._execution_epoch or self._target_running(
            identity.get("target")
        ):
            response.update(quiescent=False, workspace_status="unknown")
            response.pop("credentials_present", None)

    async def inspect(self, data: JsonObject) -> JsonObject:
        """Inspect exact identity on this exclusive journal instance without secrets."""
        record = await self.journal.call(self.journal.lookup, data.get("operation_id"))
        if not self.is_connected():
            return {"status": "unknown", "execution_finished": False}
        response: JsonObject = {
            "instance_id": self.journal.instance_id,
            "status": "unknown",
            "execution_finished": False,
            "outcome_known": False,
        }
        identity = (
            record[0]
            if record
            else {k: data.get(k) for k in ("operation_id", *_IDENTITY_FIELDS)}
        )
        if data.get("operation_id") in self.running:
            return {**response, "status": "running"}
        if any(identity.get(k) != data.get(k) for k in _IDENTITY_FIELDS):
            return response
        blocked = await self._recover_for_inspection(response, record, identity)
        if blocked is not None:
            return blocked
        await self._inventory_evidence(response, identity)
        response["identity"] = _public_identity(identity)
        return self._inspection_answer(response, record, data["operation_id"])

    def _inspection_answer(
        self, response: JsonObject, record: OperationRecord | None, operation_id: str
    ) -> JsonObject:
        """Answer with the running, unrecorded or terminal status."""
        if operation_id in self.running:
            return {**response, "status": "running"}
        if not record:
            # Automatic recovery seals this identity before releasing a backend
            # allocation which never reached this journal. No recipe is rerun.
            return {
                **response,
                "execution_finished": response.get("quiescent", False),
                "diagnostic_code": "identity_not_recorded",
            }
        return _terminal_response(response, record)

    @staticmethod
    def _recovery_blocked(
        response: JsonObject, identity: JsonObject, error: RecoveryConflictError
    ) -> JsonObject:
        """Report proven ownership contradiction without asserting quiescence."""
        return {
            **response,
            "identity": _public_identity(identity),
            "status": "unknown",
            "execution_finished": False,
            "quiescent": False,
            "recovery_blocked_code": error.code,
            "diagnostic": str(error),
        }

    async def _reconcile(self, identity: JsonObject) -> Outcome | None:
        """Prove the interrupted operation's outcome when a reconciler exists."""
        return await self.reconciler(identity) if self.reconciler else None

    async def _interrupted_outcome(self, identity: JsonObject) -> Outcome | None:
        """Prove or seal one interrupted operation; ``None``: try again later."""
        build = identity.get("failure_event") == "image:build_failed"
        proof = None if build else await self._reconcile(identity)
        if not proof and isinstance(self.observer, InterruptionRecovery):
            await self.observer.recover_interrupted_operation(identity)
        if build:
            if not await self._build_guests_quiescent():
                return None
            proof = await self._reconcile(identity)
        if proof:
            event, result = proof
            result.pop("failure_event", None)
            result.update(execution_finished=True)
            result.setdefault("outcome_known", True)
            return event, result
        event = identity.pop("failure_event")
        return event, _interrupted(identity)

    async def _recover_one(self, interrupted_id: str, identity: JsonObject) -> bool:
        """Finish one interrupted operation; return whether it is resolved.

        Any failure keeps the operation unresolved for the next recovery pass:
        it is logged, never raised, so the other operations are still resolved.
        """
        try:
            outcome = await self._interrupted_outcome(identity)
            if outcome is None:
                return False
            event, result = outcome
            await self.journal.call(self.journal.finish, interrupted_id, event, result)
        except Exception:
            logger.exception("operation_recovery_failed", operation_id=interrupted_id)
            return False
        self._unresolved.pop(interrupted_id, None)
        return True

    async def _recover_unfinished(self) -> None:
        """Resolve operations a crash interrupted, once per runner start."""
        async with self._recovery_lock:
            if self._recovered or await asyncio.to_thread(disk_helpers_active):
                return
            complete = True
            for interrupted_id, identity in await self.journal.call(
                self.journal.unfinished
            ):
                if interrupted_id in self.running:
                    continue
                resolved = await self._recover_one(interrupted_id, identity)
                complete = complete and resolved
            self._recovered = complete

    async def _emit_quietly(self, emit: Callable[[], Awaitable[None]]) -> bool:
        """Deliver one event; a transport/runtime failure stops this pass."""
        try:
            await emit()
        except Exception:
            # Transport/runtime failures end this pass; replay retries later.
            logger.debug("operation_delivery_failed", exc_info=True)
            return False
        return True

    async def replay(self, op_id: str | None = None, *, recover: bool = True) -> None:
        """Retry delivery until backend durably acknowledges."""
        if recover and not self._recovered:
            await self._recover_unfinished()
        if op_id is None:
            await self.heartbeat()
        for event, data in await self.journal.call(self.journal.pending, op_id):
            result = _result_payload(event, data)
            if result is None:
                continue
            delivered = await self._emit_quietly(
                lambda result=result: self.emit(protocol.OPERATION_RESULT, result)
            )
            if not delivered:
                return

    async def heartbeat(self) -> None:
        """Renew executing operations from memory even when journal IO is delayed."""
        for identity in list(self._bindings.values()):
            delivered = await self._emit_quietly(
                lambda identity=identity: self.emit(
                    protocol.OPERATION_HEARTBEAT,
                    conform(protocol.OPERATION_HEARTBEAT, identity),
                )
            )
            if not delivered:
                return

    async def _build_effects_settled(self, binding: JsonObject, event: str) -> bool:
        """Clean an image build's guests; ``False`` while effects may continue."""
        if event not in {"image:built", "image:build_failed"}:
            return True
        if isinstance(self.observer, InterruptionRecovery):
            try:
                await self.observer.recover_interrupted_operation(
                    {**binding, "failure_event": "image:build_failed"}
                )
            except Exception:
                logger.exception(
                    "image_build_cleanup_unverified",
                    operation_id=binding["operation_id"],
                )
                return False
        if not await self._build_guests_quiescent(binding["operation_id"]):
            # Cleanup may fail while the script still runs inside its guest.
            # Keep the original unfinished identity and target fence; recovery
            # can seal it only after those untracked effects have ended.
            logger.warning(
                "image_build_effects_unverified", operation_id=binding["operation_id"]
            )
            return False
        return True

    async def _observed(self, workspace_id: str) -> tuple[JsonObject, str] | None:
        """Observe the workspace; a failed inspection is no proof (``None``)."""
        if not isinstance(self.observer, IncarnationObserver):
            return None
        try:
            return await self.observer.workspace_incarnation(workspace_id)
        except Exception:
            # A failed inspection is not proof of any workspace state.
            logger.debug("workspace_inspection_failed", exc_info=True)
            return None

    def _lifecycle_checkpoints(self) -> bool:
        """Whether the lifecycle writes its checkpoints under its own mutex."""
        lifecycle = getattr(self.observer, "lifecycle", None)
        return getattr(lifecycle, "checkpoint_hook", None) is not None

    async def _checkpoint_outcome(
        self, binding: JsonObject, event: str, result: JsonObject
    ) -> None:
        """Checkpoint a workspace outcome when the lifecycle does not.

        Production lifecycle checkpoints are written while holding its
        workspace mutex. Re-observing after it returns could attach an older
        result to a later credential injection/incarnation.
        """
        workspace_id = binding.get("workspace_id")
        if not workspace_id or self._lifecycle_checkpoints():
            return
        if not isinstance(self.observer, IncarnationObserver):
            return
        observed = await self._observed(workspace_id)
        if not observed or event not in _CHECKPOINTED_EVENTS:
            return
        incarnation, state = observed
        await self.journal.call(
            self.journal.checkpoint,
            workspace_id,
            incarnation,
            {
                "event": event,
                "operation_id": binding["operation_id"],
                "state": state,
                "credentials_present": result.get("credentials_present"),
                "initialized": event != "workspace:stopped",
            },
        )

    async def _capture_proven_clean(self, binding: JsonObject) -> bool:
        """Whether a failed capture's source is proven stopped and scrubbed."""
        workspace_id = binding.get("workspace_id", "")
        observed = await self._observed(workspace_id)
        if not observed:
            return False
        proof = await self.journal.call(self.journal.proof, workspace_id, observed[0])
        return bool(
            proof
            and proof.get("credentials_present") is False
            and proof.get("state") in {"exited", "stopped"}
            and observed[1] in {"exited", "stopped"}
        )

    async def _finish(self, binding: JsonObject, event: str, data: JsonObject) -> None:
        """Verify effects, commit the outcome, then publish a replayable envelope."""
        result: JsonObject = {**(data or {}), **binding, "execution_finished": True}
        if not await self._build_effects_settled(binding, event):
            return
        await self._checkpoint_outcome(binding, event, result)
        if (
            event == "image_instance:failed"
            and isinstance(self.observer, IncarnationObserver)
            and not await self._capture_proven_clean(binding)
        ):
            result.update(diagnostic_code="interrupted", outcome_known=False)
        await self.journal.call(
            self.journal.finish, binding["operation_id"], event, result
        )
        self._unresolved.pop(binding["operation_id"], None)
        await self.replay(binding["operation_id"])

    async def safe_retry(self, event: str, data: JsonObject) -> bool:
        """Retry only terminated workspace effects with a complete fresh observation."""
        if not isinstance(self.observer, IncarnationObserver):
            return False
        observed = await self.observer.workspace_incarnation(
            data.get("workspace_id", "")
        )
        if event == "task:remove_workspace":
            # Runtime implementation preserves cache until deletion succeeds.
            return observed is not None
        if observed is None:
            return False
        if event == "task:stop_workspace":
            return observed[1] == "running"
        return observed[1] in {"running", "exited", "stopped"}

    async def execute(self, event: str, payload: object) -> JsonObject | None:
        """Shield durable admission and execution from transport cancellation."""
        if event not in COMMANDS:
            raise ValueError(f"Unsupported lifecycle command: {event}")
        data = json_object(payload)
        if data is None or not all(
            key in data for key in ("operation_id", "attempt", "target", "runner_id")
        ):
            return None
        # Admission includes an uninterruptible fsync. A lost delivery waiter
        # must not strand a committed operation which never started.
        task = asyncio.create_task(self._admit(event, data))
        self._admissions.add(task)
        task.add_done_callback(self._admissions.discard)
        return await asyncio.shield(task)

    async def _execute_with_retries(
        self, event: str, data: JsonObject
    ) -> CommandResult:
        """Execute the command, retrying retryable failures on a fresh observation."""
        outcome = await self.commands.execute(event, data)
        for execution_attempt in range(1, 3):
            if outcome.event not in TERMINAL:
                raise ValueError("Command returned an unsupported terminal event")
            if (
                outcome.event != "workspace:error"
                or not outcome.retryable
                or event not in _RETRIED_COMMANDS
                or not await self.safe_retry(event, data)
            ):
                return outcome
            await asyncio.sleep(2 ** (execution_attempt - 1))
            outcome = await self.commands.execute(event, data)
        if outcome.event not in TERMINAL:
            raise ValueError("Command returned an unsupported terminal event")
        return outcome

    async def _run(
        self, event: str, data: JsonObject, binding: JsonObject
    ) -> JsonObject | None:
        """Execute one admitted operation and commit its terminal outcome.

        Any failure of the handler or the outcome checks still finishes the
        operation, with its recorded failure event and an unknown outcome.
        """
        op_id = data["operation_id"]
        token = active_operation.set(binding)
        try:
            outcome = await self._execute_with_retries(event, data)
            await self._finish(binding, outcome.event, outcome.data)
        except Exception:
            logger.warning(
                "operation_handler_failed", operation_id=op_id, exc_info=True
            )
            record = await self.journal.call(self.journal.lookup, op_id)
            failure_event = record[0]["failure_event"] if record else "workspace:error"
            await self._finish(
                binding,
                failure_event,
                {
                    **binding,
                    "error": "Handler failed; resources preserved for retry",
                    "diagnostic_code": "handler_failed",
                    "outcome_known": False,
                },
            )
            return None
        finally:
            active_operation.reset(token)
            self.running.pop(op_id, None)
            self._bindings.pop(op_id, None)
            self._execution_epoch += 1
            if op_id in self._unresolved:
                self._recovered = False
        return outcome.response

    async def _admit(self, event: str, data: JsonObject) -> JsonObject | None:
        op_id = data["operation_id"]
        binding = {key: data[key] for key in _BINDING_FIELDS if key in data}
        task: asyncio.Task[JsonObject | None] | None = None
        async with self._admission_lock:
            if self._closing:
                return None
            if any(
                identity.get("target") == data["target"] and running_id != op_id
                for running_id, identity in (self._bindings | self._unresolved).items()
            ):
                return None
            if await self.journal.call(self.journal.begin, event, data):
                task = asyncio.create_task(self._run(event, data, binding))
                self.running[op_id] = task
                self._bindings[op_id] = binding
                self._unresolved[op_id] = binding
                self._execution_epoch += 1
        if task is not None:
            return await asyncio.shield(task)
        await self.replay(op_id)
        record = await self.journal.call(self.journal.lookup, op_id)
        if event == "task:inject_credentials" and record and record[2]:
            return {
                **record[2],
                "ok": record[1] == "workspace:credentials_injected",
            }
        return None
