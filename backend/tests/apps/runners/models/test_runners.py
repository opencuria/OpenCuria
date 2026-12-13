"""Runner rows: secret-free labels, presence, defaults and metric ownership."""

from __future__ import annotations

import pytest
from django.db import IntegrityError
from django.utils import timezone

from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from common.utils import hash_token
from tests.apps.runners.factories import create_runner

pytestmark = pytest.mark.django_db


def test_a_new_runner_is_offline_with_the_default_vm_sizes(organization):
    runner = Runner.objects.create(
        api_token_hash=hash_token("t"), organization=organization
    )
    assert (runner.status, runner.is_online) == (RunnerStatus.OFFLINE, False)
    assert (runner.qemu_default_vcpus, runner.qemu_default_memory_mb) == (2, 4096)
    assert (runner.qemu_min_disk_size_gb, runner.qemu_max_disk_size_gb) == (20, 200)
    assert runner.qemu_max_active_vcpus is None


def test_only_the_online_status_is_presence(organization):
    for status in RunnerStatus:
        runner = Runner(status=status, organization=organization)
        assert runner.is_online is (status == RunnerStatus.ONLINE)


def test_labels_name_the_runner_or_its_id_prefix_never_the_token(organization):
    named = create_runner(organization, name="gpu-01")
    unnamed = create_runner(organization, name="", status=RunnerStatus.OFFLINE)
    assert str(named) == "Runner(gpu-01, online)"
    assert str(unnamed) == f"Runner({str(unnamed.id)[:8]}, offline)"
    assert named.api_token_hash not in str(named)


def test_token_hashes_are_unique(organization):
    Runner.objects.create(api_token_hash="a" * 64, organization=organization)
    with pytest.raises(IntegrityError):
        Runner.objects.create(api_token_hash="a" * 64, organization=organization)


def test_metrics_belong_to_their_runner_and_go_with_it(runner):
    now = timezone.now()
    sample = RunnerSystemMetrics.objects.create(
        runner=runner,
        timestamp=now,
        cpu_usage_percent=12.5,
        ram_used_bytes=1,
        ram_total_bytes=2,
        disk_used_bytes=3,
        disk_total_bytes=4,
    )
    assert str(sample) == f"RunnerSystemMetrics(runner={runner.id}, ts={now})"
    assert sample.vm_metrics is None
    runner.delete()
    assert not RunnerSystemMetrics.objects.exists()


def test_runners_go_with_their_organization(organization, runner):
    organization.delete()
    assert not Runner.objects.filter(id=runner.id).exists()
