"""Windows installation media: pinned inputs, administrator ISO and setup media."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import shutil
import tarfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.operations.commands import LifecycleCommands
from src.operations.evidence import WorkspaceEvidence
from src.runtime.diagnostics import WINDOWS_MEDIA_UNAVAILABLE, OperationRejectedError
from src.runtime.guest_paths import GUEST_TMP
from src.runtime.qemu import windows_media
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.runtime.qemu.windows_media import (
    PinnedFile,
    WindowsMedia,
    render_autounattend,
    windows_edition,
)
from src.service import WorkspaceService
from src.services.operation_journal import SECRET_FIELDS, Journal
from src.services.windows_activation import (
    WindowsActivationService,
    _parse_result,
    validate_activation,
)
from tests.support.runtime import FakeRuntime, running, runtime_of


def _media(tmp_path: Path, **settings: object) -> WindowsMedia:
    return WindowsMedia(
        RunnerSettings.model_validate(
            {"qemu_image_cache_dir": str(tmp_path), **settings}
        )
    )


def test_editions_from_base_distros() -> None:
    assert windows_edition("windows:11") == "pro"
    assert windows_edition(" Windows:11-Enterprise ") == "enterprise"
    assert windows_edition("windows:11-pro-workstations") == "pro-workstations"
    for invalid in ("windows:10", "windows:11-home", "ubuntu:24.04"):
        with pytest.raises(OperationRejectedError) as rejected:
            windows_edition(invalid)
        assert rejected.value.code == WINDOWS_MEDIA_UNAVAILABLE


def test_answer_file_selects_the_edition_without_activating() -> None:
    answers = render_autounattend("enterprise")
    assert "<Value>Windows 11 Enterprise</Value>" in answers
    assert "XGVPP-NMH47-7TTHJ-W3FW7-8HV2C" in answers
    assert "{" not in answers
    # The system partition is last so it can always grow with the disk.
    assert answers.count("<CreatePartition ") == 3
    assert "PreventDeviceEncryption" in answers


def test_missing_iso_is_reported(tmp_path) -> None:
    for settings in ({}, {"windows_iso": ""}, {"windows_iso": str(tmp_path / "x.iso")}):
        with pytest.raises(OperationRejectedError) as rejected:
            _media(tmp_path, **settings).resolve_iso()
        assert rejected.value.code == WINDOWS_MEDIA_UNAVAILABLE


def test_local_iso_is_hashed_once_and_checked(tmp_path) -> None:
    iso = tmp_path / "win.iso"
    iso.write_bytes(b"windows")
    digest = hashlib.sha256(b"windows").hexdigest()
    media = _media(tmp_path / "cache", windows_iso=str(iso), windows_iso_sha256=digest)
    assert media.resolve_iso() == (iso, digest)
    # The cached digest is reused for an unchanged file.
    assert media._iso_digest(iso) == digest

    wrong = _media(
        tmp_path / "cache", windows_iso=str(iso), windows_iso_sha256="0" * 64
    )
    with pytest.raises(OperationRejectedError, match="checksum"):
        wrong.resolve_iso()


def test_pinned_files_are_verified_and_replaced_when_corrupt(
    tmp_path, monkeypatch
) -> None:
    content = b"component"
    pin = PinnedFile(
        "c.bin",
        "https://example.invalid/c.bin",
        hashlib.sha256(content).hexdigest(),
        len(content),
    )
    media = _media(tmp_path)
    downloads = []

    def download(url, target, *, size, sha256):
        downloads.append(url)
        target.write_bytes(content)
        media._verify(target, size=size, sha256=sha256)

    monkeypatch.setattr(media, "_download", download)
    assert media.ensure_pinned(pin).read_bytes() == content
    assert media.ensure_pinned(pin).read_bytes() == content
    assert len(downloads) == 1

    (media.cache_dir / "c.bin").write_bytes(b"tampered")
    media.ensure_pinned(pin)
    assert len(downloads) == 2

    def failing(url, target, *, size, sha256):
        raise OSError("offline")

    (media.cache_dir / "c.bin").unlink()
    monkeypatch.setattr(media, "_download", failing)
    with pytest.raises(OperationRejectedError) as rejected:
        media.ensure_pinned(pin)
    assert rejected.value.code == WINDOWS_MEDIA_UNAVAILABLE


def test_base_cache_key_follows_edition_iso_and_assets(tmp_path) -> None:
    media = _media(tmp_path)
    pro = media.base_path("pro", "a" * 64)
    assert pro == media.base_path("pro", "a" * 64)
    assert pro != media.base_path("enterprise", "a" * 64)
    assert pro != media.base_path("pro", "b" * 64)

    assert not media.base_ready(pro)
    pro.parent.mkdir(parents=True, exist_ok=True)
    pro.write_bytes(b"disk")
    media.record_base(pro, {"edition": "pro"})
    assert media.base_ready(pro)
    pro.write_bytes(b"changed disk")
    assert not media.base_ready(pro)


def test_generalize_survives_packages_that_refuse_removal() -> None:
    """A package refusing removal (0x80073CFA) never skips sysprep."""
    script = (windows_media.ASSETS / "generalize.ps1").read_text()
    lines = [line.strip() for line in script.splitlines()]
    removals = [
        i for i, line in enumerate(lines) if line.startswith("Remove-AppxPackage")
    ]

    # All users first, then this user; each attempt fails on its own.
    assert len(removals) == 2
    assert all(lines[i - 1] == "try {" for i in removals)
    assert all("SilentlyContinue" not in lines[i] for i in removals)
    assert "kept: " in script
    # Guest scripts refresh on every build: changing them never reinstalls a base.
    assert "generalize.ps1" in windows_media.GUEST_SCRIPTS
    assert "generalize.ps1" not in windows_media.INSTALL_SCRIPTS


@pytest.mark.skipif(
    not (shutil.which("genisoimage") or shutil.which("mkisofs"))
    or not shutil.which("isoinfo"),
    reason="ISO tools are not installed",
)
def test_setup_media_layout(tmp_path, monkeypatch) -> None:
    media = _media(tmp_path / "cache")

    def pinned(pin):
        path = tmp_path / pin.name
        path.write_bytes(b"installer")
        return path

    monkeypatch.setattr(media, "ensure_pinned", pinned)
    iso = media.build_setup_iso("pro", tmp_path / "setup.iso")
    isoinfo = host_program("isoinfo")
    listing = run_host_program(
        [isoinfo, "-J", "-f", "-i", str(iso)], timeout=30
    ).stdout.split()
    assert "/autounattend.xml" in listing
    for name in windows_media.SETUP_SCRIPTS:
        assert f"/opencuria/{name}" in listing
    assert f"/installers/{windows_media.MSYS2.name}" in listing
    manifest = run_host_program(
        [isoinfo, "-J", "-x", "/opencuria/media.json", "-i", str(iso)], timeout=30
    ).stdout
    assert json.loads(manifest)["msys2_packages"] == list(windows_media.MSYS2_PACKAGES)
    assert not (tmp_path / "setup.iso.stage").exists()


def test_cached_base_serves_builds_without_the_iso(tmp_path) -> None:
    media = _media(tmp_path)
    assert media.cached_base("pro") is None
    base = media.base_path("pro", "c" * 64)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_bytes(b"disk")
    media.record_base(base, {"edition": "pro", "iso_sha256": "c" * 64})
    assert media.cached_base("pro") == base
    assert media.cached_base("enterprise") is None
    # A base installed with other assets (renamed key) is never reused.
    stale = base.with_name("windows-11-pro-0000000000000000.qcow2")
    base.rename(stale)
    base.with_suffix(".base.json").rename(stale.with_suffix(".base.json"))
    assert media.cached_base("pro") is None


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
    async def put_archive(self, instance_id: str, path: str, data: bytes) -> None:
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


def test_activation_requests_are_never_journaled() -> None:
    assert "windows_activation" in SECRET_FIELDS
    assert "windows_activation_result" not in SECRET_FIELDS


def test_journal_keeps_the_outcome_but_not_the_request(tmp_path) -> None:
    journal = Journal(str(tmp_path), defer_recovery=True)
    operation = str(uuid.uuid4())
    request = {
        "operation_id": operation,
        "workspace_id": str(uuid.uuid4()),
        "windows_activation": {"mode": "key", "product_key": KEY},
    }
    try:
        assert journal.begin("task:resume_workspace", request)
        journal.finish(
            operation,
            "workspace:resumed",
            {
                **request,
                "windows_activation_result": {"status": "failed", "code": "0x803F7001"},
            },
        )
        record = journal.lookup(operation)
        assert record is not None
        identity, event, result = record
        assert event == "workspace:resumed"
        assert result is not None
        assert result["windows_activation_result"] == {
            "status": "failed",
            "code": "0x803F7001",
        }
        assert "windows_activation" not in result
        journal.db.commit()
        for stored in tmp_path.glob("operations.sqlite3*"):
            assert KEY.encode() not in stored.read_bytes()
        assert KEY not in json.dumps(identity)
    finally:
        journal.close()


async def test_lifecycle_results_carry_the_activation_outcome(tmp_path) -> None:
    workspace_id = uuid.uuid4()
    settings = RunnerSettings.model_validate({"state_dir": str(tmp_path)})
    service = WorkspaceService(FakeRuntime(), settings)
    activate = AsyncMock(return_value={"status": "failed", "code": "0xC004F074"})
    create_workspace = AsyncMock(return_value=(workspace_id, False))
    resume_workspace = AsyncMock(return_value=False)
    service.windows_activation.activate = activate
    service.lifecycle.create_workspace = create_workspace
    service.lifecycle.resume_workspace = resume_workspace
    journal = Journal(str(tmp_path), defer_recovery=True)
    commands = LifecycleCommands(
        service, WorkspaceEvidence(service, journal), AsyncMock()
    )

    created = await commands.on_create_workspace(
        {
            "task_id": "t",
            "workspace_id": str(workspace_id),
            "base_image_path": "/images/windows.qcow2",
            "guest_os": "windows",
            "windows_activation": {"mode": "kms", "kms_host": ""},
        }
    )
    assert created.data["windows_activation_result"] == {
        "status": "failed",
        "code": "0xC004F074",
    }
    create_workspace.assert_awaited_once()
    assert create_workspace.await_args_list[0].args[1].setup.guest_os == "windows"

    resumed = await commands.on_resume_workspace(
        {"task_id": "t", "workspace_id": str(workspace_id)}
    )
    assert "windows_activation_result" not in resumed.data
    activate.assert_awaited_once()
    resume_workspace.assert_awaited_once()
    journal.close()
