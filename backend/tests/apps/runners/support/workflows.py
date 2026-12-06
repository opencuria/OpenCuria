"""Workflow helpers shared by runner tests: results, inventory and races."""

from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from types import FunctionType
from typing import Any, TypeVar
from unittest.mock import Mock, patch

import pytest
from django.db import connection, connections, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.credentials.services.credentials import CredentialSvc
from apps.runners.domain.deletion import DeletionTarget
from apps.runners.domain.image_results import BuildResult
from apps.runners.enums import TaskType
from apps.runners.models.images import ImageDefinition, ImageInstance
from apps.runners.models.inventory import InventorySnapshot
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
)
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.disposition import (
    DispositionRepository,
    DispositionState,
)
from apps.runners.repositories.image_generations import ImageGenerationRepository
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.repositories.locking import lock_runner
from apps.runners.schemas.runners import RunnerStorageOut
from apps.runners.services.capture import CaptureService
from apps.runners.services.infra.harness_gateway import get_harness_gateway
from apps.runners.services.operation_results import apply_result
from apps.runners.services.recreate import RecreateService
from apps.runners.services.storage import StorageService
from common.generated.realtime_runner import JsonObject
from tests.apps.runners.factories import build_version_fields, capture_version_fields


def run_program(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    check: bool = False,
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    """Run a script or tool under test from an argv list (never a shell string)."""
    return subprocess.run(  # noqa: S603 -- argv lists the tests build, no shell
        list(argv),
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
    )


def has_busy_agent(workspace_id: uuid.UUID) -> bool:
    """Busy check the runner service passes to lifecycle admissions."""
    return get_harness_gateway().has_busy_session(workspace_id)


ValueT = TypeVar("ValueT")


def required(value: ValueT | None) -> ValueT:
    """Return a relation the scenario has set; fail the test when it is unset."""
    assert value is not None
    return value


def result(
    service: Any, runner: Runner, task: Task | None, event: str, **extra: Any
) -> bool:
    """Apply the runner result ``event`` to the scenario's ``task``."""
    task = required(task)
    row = LifecycleCommand.objects.get(task=task)
    data = OperationRepository.envelope(
        row, {"task_id": str(task.id), "workspace_id": str(task.workspace_id), **extra}
    )
    return apply_result(service, str(runner.id), event, data)


def drive(service: Any, runner: Runner, request: Any, event: str, **extra: Any):
    """Complete the current recreate child with ``event`` and tick recreation."""
    request.refresh_from_db()
    assert result(service, runner, request.child, event, **extra)
    return RecreateService.tick()


def evidence(command: LifecycleCommand, observed: str = "stopped") -> JsonObject:
    """Fresh authenticated proof of a sealed, quiescent interruption."""
    return {
        "identity": OperationRepository.envelope(command, {}),
        "instance_id": "exclusive-current-process",
        "status": "terminal",
        "execution_finished": True,
        "quiescent": True,
        "outcome_known": False,
        "workspace_status": observed,
    }


def interrupted_capture(service: Any, runner: Runner, workspace: Any, phase: str):
    """Allocate a real capture and fence its requested child phase."""
    workspace.credentials_present = True
    workspace.save()
    _, child = CaptureService.allocate(
        workspace.id, "interrupted capture", has_busy_agent=has_busy_agent
    )
    if phase != "stop":
        assert result(
            service, runner, child, "workspace:stopped", credentials_present=False
        )
        CaptureService.tick()
    request = CaptureRequest.objects.get(workspace=workspace)
    if phase == "resume":
        assert result(
            service,
            runner,
            request.child,
            "image_instance:created",
            image_ref="/retained-capture.qcow2",
            name="interrupted capture",
            size_bytes=123,
        )
        with patch.object(
            CredentialSvc,
            "resolve_workspace_credentials",
            side_effect=RuntimeError("credential unavailable"),
        ):
            CaptureService.tick()
        request.refresh_from_db()
    assert request.phase == phase
    OperationRepository.intervene(required(request.child), "Unknown child outcome")
    command = LifecycleCommand.objects.get(task=request.child)
    proof = {
        **evidence(command),
        "status": "unknown",
    }
    proof.pop("workspace_status")
    return request, command, proof


def request_build(
    definition: ImageDefinition,
    runner: Runner,
    user: Any,
    rendered: str = "#!/bin/bash\napt-get install -y git\n",
):
    """Request the next build generation; returns ``(job, image, task)``."""
    return ImageGenerationRepository.request(
        definition=definition,
        runner=runner,
        created_by=user,
        rendered_input={"init_script": rendered},
    )


def finish_build(job: Any, image: ImageInstance, task: Task, **kwargs: Any):
    """Publish a build result for ``image`` as reported by the job's runner."""
    return ImageGenerationRepository.finish(
        BuildResult(
            build_job_id=str(job.id),
            task_id=str(task.id),
            runner_id=str(job.runner_id),
            runner_ref=image.runner_ref,
            **kwargs,
        )
    )


def scan(sequence=1, complete=True, epoch=None, resources=None) -> JsonObject:
    """A QEMU inventory report."""
    return {
        "schema_version": 1,
        "inventory_epoch": epoch or str(uuid.uuid4()),
        "inventory_sequence": sequence,
        "complete": complete,
        "runtimes": [
            {
                "collected_at": timezone.now().isoformat(),
                "complete": complete,
                "errors": [] if complete else ["inspection failed"],
                "resources": resources or [],
            }
        ],
    }


def published_image(runner: Runner, user: Any, name: str = "base", **kw: Any):
    """A published capture, or a build of ``build_job``, with its creating task."""
    if "build_job" in kw:
        identity = build_version_fields(runner, build_job=kw.pop("build_job"))
        task_type = TaskType.BUILD_IMAGE
    elif "captured_image" in kw:
        identity = {}
        task_type = TaskType.CREATE_IMAGE_INSTANCE
    else:
        identity = capture_version_fields(runner, user)
        task_type = TaskType.CREATE_IMAGE_INSTANCE
    if "creating_task" not in kw:
        kw["creating_task"] = Task.objects.create(
            runner=runner, type=task_type, status="completed"
        )
    return ImageInstance.objects.create(
        **{
            "runner": runner,
            "created_by": user,
            "name": name,
            "runner_ref": "/images/" + name,
            **identity,
            **kw,
        }
    )


def superseded(runner: Runner, user: Any, name: str = "base") -> ImageInstance:
    """A captured version that a newer one replaced as its line's latest."""
    old = published_image(runner, user, name)
    published_image(
        runner, user, name + "-v2", captured_image=old.captured_image, generation=2
    )
    return old


def dispatched():
    """Runner tasks other than the ones that created the test images."""
    return Task.objects.exclude(pk__in=ImageInstance.objects.values("creating_task_id"))


def resource(obj: Any, dependencies=()) -> JsonObject:
    """The runner's inventory entry of an image version or a workspace."""
    if isinstance(obj, ImageInstance):
        return {
            "resource_id": obj.runner_ref,
            "kind": "image",
            "managed": True,
            "state": "ready",
            "metadata": {
                "image_instance_id": str(obj.id),
                "operation_id": str(obj.creating_task_id),
            },
            "dependencies": list(dependencies),
        }
    return {
        "resource_id": "/workspaces/" + str(obj.id),
        "kind": "workspace",
        "managed": True,
        "state": obj.status,
        "metadata": {"workspace_id": str(obj.id)},
        "dependencies": list(dependencies),
    }


def observe(runner: Runner, resources: list[JsonObject], complete: bool = True) -> None:
    """Record the next inventory scan of ``runner`` in its current epoch."""
    previous = InventorySnapshot.objects.filter(runner=runner).order_by("-id").first()
    payload = scan(
        sequence=previous.sequence + 1 if previous else 1,
        complete=complete,
        epoch=str(previous.epoch) if previous else None,
        resources=resources,
    )
    payload["runtimes"][0].pop("errors")
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)


def request_deletion(runner: Runner, user: Any, root: Any, force: bool = False):
    """Request deletion of the image ``root`` (forced with the previewed graph)."""
    graph = DeletionRepository.preview(
        DeletionTarget(runner.organization_id, "image", root.id)
    )
    return DeletionRepository.request(
        DeletionTarget(runner.organization_id, "image", root.id),
        user,
        mode="force" if force else "deferred",
        fingerprint=graph["fingerprint"] if force else "",
    )


def finish_deletion(service: Any, runner: Runner, task_id: Any) -> None:
    """Report a deletion child as deleted by the runner."""
    command = LifecycleCommand.objects.get(task_id=task_id)
    data = {
        **command.payload,
        "result": "deleted",
        "operation_id": str(task_id),
        "attempt": command.attempt,
        "target": command.target,
        "runner_id": str(runner.id),
    }
    event = (
        "workspace:removed" if command.task.workspace_id else "image_instance:deleted"
    )
    assert apply_result(service, str(runner.id), event, data)


RepositoryT = TypeVar("RepositoryT")
ResultT = TypeVar("ResultT")


def mocked_repository(base: type[RepositoryT], calls: Mock) -> type[RepositoryT]:
    """Return a subclass of a repository whose public methods are *calls* attributes.

    Services call repositories through the class, so every call reaches
    ``calls.<method>``, where the test configures and inspects it.
    """
    names = {
        name
        for klass in base.__mro__[:-1]
        for name, value in vars(klass).items()
        if not name.startswith("_")
        and isinstance(value, staticmethod | classmethod | FunctionType)
    }
    fake = type(
        f"Mocked{base.__name__}",
        (base,),
        {name: getattr(calls, name) for name in names},
    )
    assert issubclass(fake, base)
    return fake


def disposition_state(runner: Runner, task_id: uuid.UUID) -> DispositionState:
    """The disposition state of an operation the test created on *runner*."""
    state = DispositionRepository.get(runner.organization_id, task_id)
    assert state is not None
    return state


def storage_detail(user: User, runner: Runner) -> RunnerStorageOut:
    """The runner storage view as an organization admin ``user``."""
    from apps.organizations.models import Membership

    Membership.objects.get_or_create(
        user=user, organization=runner.organization, defaults={"role": "admin"}
    )
    return StorageService().detail(user, runner.organization_id, runner.id)


def race(
    runner: Runner, left: Callable[[], ResultT], right: Callable[[], ResultT]
) -> list[ResultT]:
    """Prove both connections are blocked in PostgreSQL before releasing them."""
    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    pids: Queue[int] = Queue()

    def worker(fn: Callable[[], ResultT]) -> ResultT:
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            return fn()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        with transaction.atomic():
            lock_runner(runner.id)
            futures = [pool.submit(worker, fn) for fn in (left, right)]
            ids = [pids.get(timeout=5), pids.get(timeout=5)]
            assert ids[0] != ids[1]
            deadline = time.monotonic() + 5
            while True:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE pid IN (%s, %s) AND wait_event_type = 'Lock'",
                        ids,
                    )
                    blocked = cursor.fetchone()[0]
                if blocked == 2:
                    break
                assert time.monotonic() < deadline, (
                    "both workers must reach real DB lock contention"
                )
                time.sleep(0.01)
        return [f.result(timeout=15) for f in futures]
