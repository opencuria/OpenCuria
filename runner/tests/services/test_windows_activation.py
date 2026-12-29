"""Windows license activation: validated requests, key on stdin, reported outcomes."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
import uuid

import pytest
from typing_extensions import override

from src.runtime.guest_paths import GUEST_TMP
from src.services.windows_activation import (
    WindowsActivationService,
    _parse_result,
    validate_activation,
)
from tests.support.runtime import FakeRuntime, running, runtime_of

KEY = "ABCDE-FGHIJ-KLMNO-PQRST-UVWXY"


def test_requests_are_validated() -> None:
    assert validate_activation({"mode": "key", "product_key": KEY}) == {
        "mode": "key",
        "product_key": KEY,
    }
    assert validate_activation({"mode": "kms", "kms_host": "kms.example:1688"}) == {
        "mode": "kms",
        "kms_host": "kms.example:1688",
    }
    assert validate_activation({"mode": "kms"}) == {"mode": "kms", "kms_host": ""}
    assert validate_activation({"mode": "none", "product_key": KEY}) == {"mode": "none"}
    for invalid in (
        None,
        {"mode": "key", "product_key": "abc"},
        {"mode": "key", "product_key": KEY + "; rm -rf /"},
        {"mode": "kms", "kms_host": "host; reboot"},
        {"mode": "other"},
    ):
        with pytest.raises(
            ValueError,
            match=r"Invalid (KMS host|Windows activation|Windows product key)",
        ):
            validate_activation(invalid)


def test_results_come_only_from_the_scripts_json_line() -> None:
    assert _parse_result(0, 'noise\n{"status":"activated","code":""}\n') == {
        "status": "activated",
        "code": "",
    }
    assert _parse_result(0, '{"status":"failed","code":"0xC004F074"}') == {
        "status": "failed",
        "code": "0xC004F074",
    }
    assert _parse_result(1, "boom") == {"status": "failed", "code": "exit_1"}
    assert _parse_result(0, '{"status":"maybe"}') == {
        "status": "failed",
        "code": "exit_0",
    }


class _Runtime(FakeRuntime):
    def __init__(self, stdout: str = '{"status":"activated","code":""}') -> None:
        self.archives: list[tuple[str, bytes]] = []
        self.calls: list[tuple[list[str], bytes]] = []
        self.stdout = stdout
        self.error: Exception | None = None
        self.delay = 0.0

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        self.archives.append((path, data))

    @override
    async def exec_with_input(
        self,
        instance_id: str,
        command: list[str],
        data: bytes,
        workdir: str | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str, str]:
        self.calls.append((command, data))
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return 0, self.stdout, ""


def _service(runtime: _Runtime) -> WindowsActivationService:
    return WindowsActivationService(running("guest"), runtime_of(runtime))


async def test_product_key_travels_on_stdin_only() -> None:
    runtime = _Runtime()
    result = await _service(runtime).activate(
        uuid.uuid4(), {"mode": "key", "product_key": KEY}
    )
    assert result == {"status": "activated", "code": ""}
    ((command, stdin),) = runtime.calls
    assert KEY not in " ".join(command)
    assert json.loads(stdin) == {"mode": "key", "product_key": KEY}
    path, archive = runtime.archives[0]
    assert path == GUEST_TMP
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        (member,) = tar.getmembers()
        extracted = tar.extractfile(member)
        assert extracted is not None
        script = extracted.read().decode()
    assert member.name.endswith(".ps1")
    assert member.mode == 0o600
    assert KEY not in script
    assert "[Console]::In.ReadToEnd()" in script
    assert "rm -f" in command[-1]


async def test_no_request_means_no_guest_work() -> None:
    runtime = _Runtime()
    assert await _service(runtime).activate(uuid.uuid4(), None) is None
    assert runtime.calls == []


async def test_failures_are_reported_never_raised(monkeypatch) -> None:
    runtime = _Runtime()
    assert await _service(runtime).activate(uuid.uuid4(), {"mode": "bogus"}) == {
        "status": "failed",
        "code": "invalid_request",
    }
    runtime.error = OSError("ssh lost")
    assert await _service(runtime).activate(uuid.uuid4(), {"mode": "none"}) == {
        "status": "failed",
        "code": "runner_error",
    }

    runtime.error = None
    runtime.delay = 10
    monkeypatch.setattr("src.services.windows_activation.ACTIVATION_TIMEOUT", 0.01)
    assert await _service(runtime).activate(uuid.uuid4(), {"mode": "none"}) == {
        "status": "failed",
        "code": "timeout",
    }


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        {"mode": "key"},
        {"mode": "key", "product_key": KEY.lower()},
        {"mode": "key", "product_key": KEY[:-1]},
        {"mode": "kms", "kms_host": 1688},
        {"mode": "kms", "kms_host": "kms.example:168899"},
        {"mode": "kms", "kms_host": "a" * 254},
        {"product_key": KEY},
    ],
)
def test_malformed_requests_are_refused(invalid) -> None:
    with pytest.raises(ValueError, match="Invalid"):
        validate_activation(invalid)


def test_a_kms_request_without_a_host_uses_discovery() -> None:
    assert validate_activation({"mode": "kms", "kms_host": None}) == {
        "mode": "kms",
        "kms_host": "",
    }


@pytest.mark.parametrize(
    ("exit_code", "stdout", "expected"),
    [
        (
            0,
            '{"status":"failed","code":"0xC004F074"}\nlater noise\n',
            {"status": "failed", "code": "0xC004F074"},
        ),
        (
            0,
            '{"status":"failed","code":"0x1"}\n{"status":"activated"}\n',
            {"status": "activated", "code": ""},
        ),
        (
            0,
            '{"status":"not_activated","code":"' + "x" * 40 + '"}',
            {"status": "not_activated", "code": "x" * 32},
        ),
        (3, '{"status":"activated"} trailing', {"status": "failed", "code": "exit_3"}),
        (
            0,
            '{"status":"activated","code":""}\n{"note": "no status"}',
            {"status": "failed", "code": "exit_0"},
        ),
        (2, "", {"status": "failed", "code": "exit_2"}),
        (
            0,
            '{"status":"activated","code":""}\n{"status": broken',
            {"status": "failed", "code": "exit_0"},
        ),
    ],
)
def test_only_the_last_json_line_counts(exit_code, stdout, expected) -> None:
    assert _parse_result(exit_code, stdout) == expected


async def test_the_guest_command_runs_and_removes_the_uploaded_script() -> None:
    runtime = _Runtime()
    await _service(runtime).activate(uuid.uuid4(), {"mode": "kms", "kms_host": ""})

    ((command, stdin),) = runtime.calls
    (path, archive) = runtime.archives[0]
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        (member,) = tar.getmembers()
    remote = f"{path}/{member.name}"
    assert command[:2] == ["sh", "-c"]
    assert f"cygpath -w {remote}" in command[2]
    assert f"rm -f {remote}; exit $status" in command[2]
    assert json.loads(stdin) == {"mode": "kms", "kms_host": ""}


async def test_each_activation_uploads_a_fresh_script_name() -> None:
    runtime = _Runtime()
    service = _service(runtime)
    await service.activate(uuid.uuid4(), {"mode": "none"})
    await service.activate(uuid.uuid4(), {"mode": "none"})

    names = set()
    for _path, archive in runtime.archives:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            names.update(member.name for member in tar.getmembers())
    assert len(names) == 2
