"""Runner persistence: sessions, heartbeats, token rotation, deletion and metrics."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.runners.domain.runner_presence import (
    RESUMING_CAPABILITIES,
    RunnerPresence,
    RunnerRegistration,
)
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
    assert list(RunnerRepository.list_serving(organization.id)) == [runner]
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
    offline = RunnerRepository.set_offline("s1")
    assert offline is not None
    runner.refresh_from_db()
    assert (runner.status, runner.sid) == ("offline", "")
    assert (offline.status, offline.sid) == ("offline", "")
    assert runner.disconnected_at == offline.disconnected_at is not None


@pytest.mark.parametrize("known_sid", ["test-sid-123", "earlier", ""])
def test_only_the_current_session_takes_a_runner_offline(runner, known_sid):
    """It may be back already, connected to another API process."""
    Runner.objects.filter(id=runner.id).update(sid="next")
    assert RunnerRepository.set_offline(known_sid) is None
    runner.refresh_from_db()
    assert (runner.status, runner.sid) == ("online", "next")


def test_a_registration_belongs_to_its_session(runner):
    registration = RunnerRegistration("process-1", "1.2", ("streams.resume",))
    registered = RunnerRepository.set_registration(runner.id, runner.sid, registration)
    assert registered is not None
    stored = (registered.process_epoch, registered.version, registered.capabilities)
    assert stored == ("process-1", "1.2", ["streams.resume"])
    # The next session is of an unknown process until it registers as well.
    RunnerRepository.set_online(registered, sid="next")
    runner.refresh_from_db()
    assert (runner.process_epoch, runner.version) == ("", "1.2")
    late = RunnerRepository.set_registration(runner.id, "test-sid-123", registration)
    assert late is None
    runner.refresh_from_db()
    assert runner.process_epoch == ""


def test_runners_are_read_by_their_ids(runner, offline_runner):
    create_runner()
    ids = {runner.id, offline_runner.id, uuid.uuid4()}
    found = RunnerRepository.list_by_ids(ids)
    assert {row.id for row in found} == {runner.id, offline_runner.id}
    assert RunnerRepository.list_by_ids([]) == []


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


def _age(runner: Runner, seconds: float, **changes: object) -> None:
    """Move everything recorded about a connection into the past."""
    before = timezone.now() - timedelta(seconds=seconds)
    fields = {"connected_at": before, "last_heartbeat_at": before, **changes}
    Runner.objects.filter(id=runner.id).update(**fields)


@pytest.mark.parametrize("beat", [True, False], ids=["silent", "never reported"])
def test_a_silent_runner_is_recorded_as_just_disconnected(runner, settings, beat):
    """Its grace starts with the record, also when the clock jumped by an hour."""
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    capabilities = sorted(RESUMING_CAPABILITIES)
    registration = RunnerRegistration("process-1", "1.2", tuple(capabilities))
    RunnerRepository.set_registration(runner.id, runner.sid, registration)
    _age(runner, 3600, **({} if beat else {"last_heartbeat_at": None}))

    assert RunnerRepository.set_silent_offline() == [runner.id]

    runner.refresh_from_db()
    assert (runner.status, runner.sid) == ("offline", "test-sid-123")
    now = timezone.now()
    assert runner.presence(now=now) is RunnerPresence.AWAY
    assert runner.presence(now=now + timedelta(seconds=301)) is RunnerPresence.GONE
    # It was connected all the time: the next heartbeat tells.
    RunnerRepository.update_heartbeat(runner)
    runner.refresh_from_db()
    assert runner.presence(now=timezone.now()) is RunnerPresence.CONNECTED


def test_only_a_lasting_silence_is_recorded(runner, offline_runner):
    before = Runner.objects.get(id=offline_runner.id).updated_at
    _age(runner, 85)
    assert RunnerRepository.set_silent_offline() == []
    runner.refresh_from_db()
    offline_runner.refresh_from_db()
    assert (runner.status, runner.disconnected_at) == ("online", None)
    assert offline_runner.updated_at == before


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
