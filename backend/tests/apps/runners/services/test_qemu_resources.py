"""QEMU sizing: runner limits, defaults, explicit values and guest minimums."""

from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.runners.domain.provisioning import disk_size_for
from apps.runners.models.runners import Runner
from apps.runners.services.composition import RunnerService
from apps.runners.services.ports import RunnerRepositories
from apps.runners.services.qemu_resources import (
    resolve_qemu_resources,
    validate_runner_qemu_limits,
)
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from common.exceptions import ConflictError

Dimension = tuple[str, str, str, int, int, int]
Resources = tuple[int | None, int | None, int | None]

DIMENSIONS = [
    ("vcpus", "vCPU", "", 1, 2, 8),
    ("memory_mb", "RAM", " MiB", 1024, 4096, 16384),
    ("disk_size_gb", "disk", " GiB", 10, 40, 200),
]


@pytest.fixture
def limits() -> Runner:
    """Distinct ranges make each dimension and fallback observable."""
    fields: dict[str, int | None] = {}
    for name, _, _, minimum, default, maximum in DIMENSIONS:
        fields.update(
            {
                f"qemu_min_{name}": minimum,
                f"qemu_default_{name}": default,
                f"qemu_max_{name}": maximum,
                f"qemu_max_active_{name}": None,
            }
        )
    return Runner(id=uuid.uuid4(), **fields)


@pytest.mark.parametrize("dimension", DIMENSIONS)
@pytest.mark.parametrize("failure", ["range", "default_low", "default_high", "total"])
def test_runner_config_errors(
    limits: Runner, dimension: Dimension, failure: str
) -> None:
    name, label, _, minimum, default, maximum = dimension
    field, value, message = {
        "range": ("min", maximum + 1, f"Runner {label} minimum cannot exceed maximum"),
        "default_low": (
            "default",
            minimum - 1,
            f"Runner default {label} must be within min/max range",
        ),
        "default_high": (
            "default",
            maximum + 1,
            f"Runner default {label} must be within min/max range",
        ),
        "total": (
            "max_active",
            default - 1,
            f"Runner total active {label} limit cannot be smaller than default {label}",
        ),
    }[failure]
    setattr(limits, f"qemu_{field}_{name}", value)
    with pytest.raises(ConflictError) as caught:
        validate_runner_qemu_limits(limits)
    assert caught.value.message == message
    assert caught.value.code == "conflict"


@pytest.mark.parametrize("at_boundary", [False, True])
def test_runner_limits_accept_unlimited_totals_and_inclusive_bounds(
    limits: Runner, at_boundary: bool
) -> None:
    if at_boundary:
        for name, _, _, _, default, _ in DIMENSIONS:
            for field in ("min", "max", "max_active"):
                setattr(limits, f"qemu_{field}_{name}", default)
    validate_runner_qemu_limits(limits)


@pytest.mark.parametrize(
    ("current", "requested", "expected"),
    [
        (None, (None, None, None), (2, 4096, 40)),
        ((4, 8192, 80), (None, None, None), (4, 8192, 80)),
        ((4, 8192, 80), (2, None, 60), (2, 8192, 60)),
        (None, (1, 1024, 10), (1, 1024, 10)),
        (None, (8, 16384, 200), (8, 16384, 200)),
    ],
)
def test_resolution_defaults_current_and_explicit_values(
    limits: Runner,
    current: tuple[int, int, int] | None,
    requested: Resources,
    expected: tuple[int, int, int],
) -> None:
    assert (
        resolve_qemu_resources(runner=limits, requested=requested, current=current)
        == expected
    )


@pytest.mark.parametrize("dimension", DIMENSIONS)
@pytest.mark.parametrize("above", [False, True])
def test_preflight_and_capacity_preserve_range_errors(
    limits: Runner,
    monkeypatch: pytest.MonkeyPatch,
    dimension: Dimension,
    above: bool,
) -> None:
    """Disk-only admission still checks all per-VM limits before aggregate use."""
    name, label, unit, minimum, _, maximum = dimension
    requested: dict[str, int | None] = {f"qemu_{item[0]}": None for item in DIMENSIONS}
    requested[f"qemu_{name}"] = maximum + 1 if above else 0
    monkeypatch.setattr(
        "apps.runners.services.workspace_capacity.RunnerRepository.get_by_id",
        Mock(return_value=limits),
    )
    calls = [
        lambda: resolve_qemu_resources(
            runner=limits,
            requested=(
                requested["qemu_vcpus"],
                requested["qemu_memory_mb"],
                requested["qemu_disk_size_gb"],
            ),
        ),
        *[
            lambda reserve=reserve: WorkspaceCapacityService.ensure(
                limits.id,
                (
                    requested["qemu_vcpus"],
                    requested["qemu_memory_mb"],
                    requested["qemu_disk_size_gb"],
                ),
                reserve_compute=reserve,
            )
            for reserve in (True, False)
        ],
    ]
    label = "Disk" if name == "disk_size_gb" else label
    for call in calls:
        with pytest.raises(ConflictError) as caught:
            call()
        assert caught.value.message == (
            f"{label} value must be between {minimum} and {maximum}{unit}"
        )
        assert caught.value.code == "conflict"


@pytest.mark.parametrize("valid", [False, True])
def test_runner_settings_validate_before_persistence(
    limits: Runner, valid: bool
) -> None:
    """Settings updates validate the resulting config, then persist once."""
    runners = Mock()
    runners.get_by_id.return_value = limits
    runners.update_qemu_settings.return_value = limits
    service = RunnerService(repositories=replace(RunnerRepositories(), runners=runners))
    changed = {"qemu_default_vcpus": 4 if valid else 9}
    if valid:
        assert (
            service.runner_lifecycle.update_runner_qemu_settings(limits.id, **changed)
            is limits
        )
        runners.update_qemu_settings.assert_called_once_with(limits, **changed)
    else:
        with pytest.raises(ConflictError) as caught:
            service.runner_lifecycle.update_runner_qemu_settings(limits.id, **changed)
        assert (
            caught.value.message == "Runner default vCPU must be within min/max range"
        )
        runners.update_qemu_settings.assert_not_called()


# -- Guest minimums -------------------------------------------------------------


def runner_limits(**overrides) -> Runner:
    values = {
        "qemu_min_vcpus": 1,
        "qemu_default_vcpus": 1,
        "qemu_max_vcpus": 8,
        "qemu_min_memory_mb": 1024,
        "qemu_default_memory_mb": 2048,
        "qemu_max_memory_mb": 16384,
        "qemu_min_disk_size_gb": 20,
        "qemu_default_disk_size_gb": 40,
        "qemu_max_disk_size_gb": 200,
    }
    values.update(overrides)
    return Runner(**values)


def resolve(runner, requested=(None, None, None), **kwargs):
    return resolve_qemu_resources(runner=runner, requested=requested, **kwargs)


def test_windows_defaults_are_raised_to_the_guest_minimum():
    runner = runner_limits()

    assert resolve(runner, guest_os="windows") == (2, 4096, 64)
    assert resolve(runner, guest_os="linux") == (1, 2048, 40)
    assert resolve(runner, current=(1, 3072, 50), guest_os="windows") == (2, 4096, 64)
    assert resolve(runner, current=(4, 8192, 100), guest_os="windows") == (
        4,
        8192,
        100,
    )
    assert resolve(runner, (4, 6144, 80), guest_os="windows") == (4, 6144, 80)


@pytest.mark.parametrize(
    ("requested", "message"),
    [
        ((1, None, None), "Windows workspaces need at least 2 vCPU"),
        ((None, 2048, None), "Windows workspaces need at least 4096 MiB RAM"),
        ((None, None, 40), "Windows workspaces need at least 64 GiB disk"),
    ],
)
def test_explicit_resources_below_the_guest_minimum_are_rejected(requested, message):
    with pytest.raises(ConflictError) as caught:
        resolve(runner_limits(), requested, guest_os="windows")

    assert caught.value.code == "resources_below_guest_minimum"
    assert caught.value.message == message


def test_linux_keeps_runner_range_errors():
    with pytest.raises(ConflictError) as caught:
        resolve(runner_limits(), (None, 512, None), guest_os="linux")

    assert caught.value.code == "conflict"
    assert caught.value.message == "RAM value must be between 1024 and 16384 MiB"


def test_runner_maximums_below_the_guest_minimum_are_rejected():
    runner = runner_limits(qemu_max_memory_mb=2048, qemu_max_disk_size_gb=50)

    with pytest.raises(ConflictError) as caught:
        resolve(runner, guest_os="windows")

    assert caught.value.code == "runner_limits_below_guest_minimum"
    assert "RAM 4096 MiB, disk 64 GiB" in caught.value.message
    assert resolve(runner, guest_os="linux") == (1, 2048, 40)


@pytest.mark.parametrize(
    ("guest_os", "min_disk", "requested", "expected"),
    [
        ("windows", None, 40, 64),
        ("windows", 80, 70, 80),
        ("windows", None, 100, 100),
        ("windows", 80, None, 80),
        ("windows", None, None, None),
        ("linux", None, 20, 20),
        ("linux", 30, 20, 30),
        ("linux", None, None, None),
    ],
)
def test_disk_size_for_applies_the_image_floor(guest_os, min_disk, requested, expected):
    image = SimpleNamespace(guest_os=guest_os, min_disk_size_gb=min_disk)

    assert disk_size_for(requested, image) == expected
