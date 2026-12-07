"""Runner persistence: sessions, heartbeats, token rotation, deletion and metrics."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageBuildJob, ImageInstance
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from apps.runners.models.workspaces import Task
from apps.runners.repositories.runners import (
    MetricsSample,
    RunnerRepository,
    RunnerSystemMetricsRepository,
)
from common.exceptions import ConflictError
from tests.apps.runners.factories import create_built_image, create_image, create_runner

pytestmark = pytest.mark.django_db


def test_sessions_identify_only_the_current_online_connection(runner, offline_runner):
    assert RunnerRepository.get_online_by_sid(runner.sid) == runner
    assert RunnerRepository.get_online_by_sid("stale") is None
    assert RunnerRepository.has_session(str(runner.id), runner.sid)
    assert not RunnerRepository.has_session(str(runner.id), "stale")
    Runner.objects.filter(id=offline_runner.id).update(sid="kept")
    assert not RunnerRepository.has_session(str(offline_runner.id), "kept")
    assert RunnerRepository.has_session(
        str(offline_runner.id), "kept", online_only=False
    )


def test_lookups_by_id_token_and_organization(runner, organization):
    assert RunnerRepository.get_by_id(runner.id) == runner
    assert RunnerRepository.get_by_id(uuid.uuid4()) is None
    assert RunnerRepository.get_by_token_hash(runner.api_token_hash) == runner
    assert RunnerRepository.get_by_token_hash("x" * 64) is None
    create_runner()
    assert list(RunnerRepository.list_by_organization(organization.id)) == [runner]
    assert RunnerRepository.list_all().count() == 2


def test_going_online_and_offline_stamps_the_connection(organization):
    runner = RunnerRepository.create(
        name="new", api_token_hash="h" * 64, organization=organization
    )
    RunnerRepository.set_online(runner, sid="s1")
    runner.refresh_from_db()
    assert (runner.status, runner.sid, runner.disconnected_at) == ("online", "s1", None)
    assert runner.connected_at is not None
    assert runner.last_heartbeat_at is not None
    RunnerRepository.set_offline(runner)
    runner.refresh_from_db()
    assert (runner.status, runner.sid) == ("offline", "")
    assert runner.disconnected_at is not None


def test_a_heartbeat_revives_only_the_current_session(runner):
    Runner.objects.filter(id=runner.id).update(
        status=RunnerStatus.OFFLINE, disconnected_at=timezone.now()
    )
    RunnerRepository.update_heartbeat(runner)
    runner.refresh_from_db()
    assert (runner.status, runner.disconnected_at) == ("online", None)
    stale = Runner.objects.get(id=runner.id)
    stale.sid = "previous"
    Runner.objects.filter(id=runner.id).update(status=RunnerStatus.OFFLINE)
    RunnerRepository.update_heartbeat(stale)
    assert Runner.objects.get(id=runner.id).status == "offline"


def test_a_heartbeat_without_session_changes_nothing(offline_runner):
    RunnerRepository.update_heartbeat(offline_runner)
    offline_runner.refresh_from_db()
    assert (offline_runner.status, offline_runner.last_heartbeat_at) == (
        "offline",
        None,
    )


def test_rotating_the_token_fences_the_old_session(runner, offline_runner):
    rotated, previous = RunnerRepository.replace_token(runner.id, "n" * 64)
    assert previous == "test-sid-123"
    assert (rotated.api_token_hash, rotated.status, rotated.sid) == (
        "n" * 64,
        "offline",
        "",
    )
    assert rotated.disconnected_at is not None
    idle, none = RunnerRepository.replace_token(offline_runner.id, "m" * 64)
    assert (none, idle.disconnected_at) == ("", None)
    Runner.objects.filter(id=offline_runner.id).update(status=RunnerStatus.ONLINE)
    sessionless, _ = RunnerRepository.replace_token(offline_runner.id, "o" * 64)
    assert sessionless.status == "offline"


def test_unused_runners_are_deleted_with_their_images_and_builds(runner, user):
    built = create_built_image(runner, user)
    captured = create_image(runner, user)
    Task.objects.create(runner=runner, type="build_image")
    previous = RunnerRepository.delete_unused(runner.id)
    assert previous == "test-sid-123"
    assert not Runner.objects.filter(id=runner.id).exists()
    assert not ImageInstance.objects.filter(id__in=[built.id, captured.id]).exists()
    assert not ImageBuildJob.objects.filter(runner_id=runner.id).exists()


def test_runners_that_hosted_workspaces_or_delete_images_stay(runner, user, workspace):
    with pytest.raises(ConflictError, match="hosted workspaces") as hosted:
        RunnerRepository.delete_unused(runner.id)
    assert hosted.value.code == "runner_in_use"
    other = create_runner(runner.organization)
    create_image(other, user, status=ImageInstance.Status.DELETING)
    with pytest.raises(ConflictError, match="image deletions"):
        RunnerRepository.delete_unused(other.id)
    assert Runner.objects.filter(id__in=[runner.id, other.id]).count() == 2


def test_vm_settings_are_saved_field_by_field(runner):
    RunnerRepository.update_qemu_settings(
        runner, qemu_max_vcpus=16, qemu_max_active_vcpus=None
    )
    runner.refresh_from_db()
    assert (runner.qemu_max_vcpus, runner.qemu_max_active_vcpus) == (16, None)


def _sample(at, cpu: float = 1.0) -> MetricsSample:
    return MetricsSample(
        timestamp=at,
        cpu_usage_percent=cpu,
        ram_used_bytes=1,
        ram_total_bytes=2,
        disk_used_bytes=3,
        disk_total_bytes=4,
        vm_metrics={"w": {"cpu": 0.5}},
    )


def test_metrics_history_latest_and_retention(runner):
    now = timezone.now()
    for hours, cpu in ((30, 1.0), (2, 2.0), (1, 3.0)):
        RunnerSystemMetricsRepository.create(
            runner, _sample(now - timedelta(hours=hours), cpu)
        )
    latest = RunnerSystemMetricsRepository.get_latest(runner.id)
    assert latest is not None
    assert (latest.cpu_usage_percent, latest.vm_metrics) == (3.0, {"w": {"cpu": 0.5}})
    history = RunnerSystemMetricsRepository.get_history(
        runner.id, now - timedelta(hours=3)
    )
    assert [sample.cpu_usage_percent for sample in history] == [2.0, 3.0]
    assert RunnerSystemMetricsRepository.purge_old(runner.id) == 1
    assert RunnerSystemMetrics.objects.filter(runner=runner).count() == 2
    assert RunnerSystemMetricsRepository.get_latest(uuid.uuid4()) is None
