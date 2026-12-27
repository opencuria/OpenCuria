"""Codex targets: layouts, entrypoints and limits per target, and Windows
publication through Cygwin and NTFS.
"""

from __future__ import annotations

import ctypes
import dataclasses
import hashlib
import json
import os
import tarfile
import uuid
from pathlib import Path

import pytest

from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.guest_paths import guest_temp_path
from tests.runtime.artifacts.codex_fixtures import (
    LINUX_FILES,
    TARGET,
    WINDOWS_TARGET,
    expected_metadata,
    make_codex_setup,
    package_bytes,
)

WINDOWS_FILES = {
    "bin/codex-app-server.exe",
    "bin/codex-code-mode-host.exe",
    "bin/codex-exec-server.exe",
    "codex-package.json",
    "codex-path/rg.exe",
    "codex-resources/codex-command-runner.exe",
    "codex-resources/codex-windows-sandbox-setup.exe",
}


# Sum of the file sizes in the official Windows archive.
WINDOWS_PACKAGE_BYTES = 479695627


WINDOWS_REAL_PACKAGE = os.environ.get("OPENCURIA_TEST_CODEX_WINDOWS_PACKAGE")


def test_codex_target_table_layouts_entrypoints_and_limits():
    mib = 1024 * 1024
    assert set(codex.TARGETS) == {
        TARGET,
        "aarch64-unknown-linux-musl",
        WINDOWS_TARGET,
    }
    for target, spec in codex.TARGETS.items():
        windows = target == WINDOWS_TARGET
        assert spec.files == (WINDOWS_FILES if windows else LINUX_FILES)
        assert spec.entrypoint in spec.files
        assert codex.package_metadata(target) == expected_metadata(target)
        assert codex.package_url(target) in codex.archive_size_limits()
        assert spec.size <= spec.max_archive_size
    assert codex.TARGETS[WINDOWS_TARGET].entrypoint == "bin/codex-app-server.exe"
    # Linux limits are unchanged; the larger Windows package has its own.
    for target in (TARGET, "aarch64-unknown-linux-musl"):
        spec = codex.TARGETS[target]
        assert (spec.max_archive_size, spec.max_package_size) == (150 * mib, 400 * mib)
    windows = codex.TARGETS[WINDOWS_TARGET]
    assert windows.size > codex.TARGETS[TARGET].max_archive_size
    assert codex.TARGETS[TARGET].max_package_size < WINDOWS_PACKAGE_BYTES
    assert windows.max_package_size >= WINDOWS_PACKAGE_BYTES
    assert windows.max_archive_size + 1 <= artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE
    with pytest.raises(ValueError, match="Unsupported Codex"):
        codex.target_for_platform("win32-arm64")
    with pytest.raises(ValueError, match="Unsupported Codex"):
        codex.target_spec("x86_64-apple-darwin")


def test_isolated_codex_path_is_the_package_path_dir_of_every_target():
    from src.runtime.guest_agent_env import ISOLATED_CODEX_PATH

    path_dir = ISOLATED_CODEX_PATH.split(":", 1)[0]
    assert path_dir == (
        f"{artifacts.ARTIFACT_GUEST_ROOT}/codex-agent/{codex.VERSION}/codex-path"
    )
    for target, spec in codex.TARGETS.items():
        assert codex.package_metadata(target)["pathDir"] == "codex-path"
        assert f"codex-path/rg{spec.executable_suffix}" in spec.files


@pytest.mark.parametrize(
    ("target", "layout"),
    [(WINDOWS_TARGET, TARGET), (TARGET, WINDOWS_TARGET), (WINDOWS_TARGET, None)],
)
def test_codex_package_layout_must_match_its_target(tmp_path, target, layout):
    path = tmp_path / "package.tar.gz"
    path.write_bytes(package_bytes(target=target, layout=layout))
    if layout is None:
        assert set(codex.inspect_package(path, target)) == WINDOWS_FILES
        with pytest.raises(ValueError, match="Unexpected Codex archive entry"):
            codex.inspect_package(path, TARGET)
    else:
        with pytest.raises(ValueError, match="Unexpected Codex archive entry"):
            codex.inspect_package(path, target)


def test_codex_windows_package_size_limit_is_enforced(tmp_path, monkeypatch):
    path = tmp_path / "package.tar.gz"
    path.write_bytes(package_bytes(target=WINDOWS_TARGET))
    monkeypatch.setitem(
        codex.TARGETS,
        WINDOWS_TARGET,
        dataclasses.replace(codex.TARGETS[WINDOWS_TARGET], max_package_size=10),
    )
    with pytest.raises(ValueError, match="size limit"):
        codex.inspect_package(path, WINDOWS_TARGET)
    monkeypatch.setitem(
        codex.TARGETS,
        WINDOWS_TARGET,
        dataclasses.replace(codex.TARGETS[WINDOWS_TARGET], max_archive_size=10),
    )
    with pytest.raises(ValueError, match="Unsafe Codex archive"):
        codex.inspect_package(path, WINDOWS_TARGET)


@pytest.mark.skipif(
    not WINDOWS_REAL_PACKAGE, reason="official Windows package not available locally"
)
def test_real_windows_codex_package_matches_pin_and_layout():
    assert WINDOWS_REAL_PACKAGE is not None
    path = Path(WINDOWS_REAL_PACKAGE)
    spec = codex.TARGETS[WINDOWS_TARGET]
    assert path.stat().st_size == spec.size
    assert codex.sha_file(path) == spec.sha256
    assert set(codex.inspect_package(path, WINDOWS_TARGET)) == WINDOWS_FILES
    with tarfile.open(path, "r:gz") as archive:
        sizes = sum(member.size for member in archive if member.isfile())
    assert sizes == WINDOWS_PACKAGE_BYTES


@pytest.mark.asyncio
async def test_codex_windows_package_installs_with_exe_entrypoint(
    tmp_path, monkeypatch
):
    manager, runtime, _ = make_codex_setup(tmp_path, monkeypatch, "win32-x64")
    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "codex-agent", "0.179.0"
    )
    assert result == {
        "ok": True,
        "path": f"{manager._guest_runtime_root}/codex-agent/0.179.0/"
        "bin/codex-app-server.exe",
        "version": "0.179.0",
        "platform": "win32-x64",
    }
    installed = Path(result["path"]).parent.parent
    files = {
        p.relative_to(installed).as_posix() for p in installed.rglob("*") if p.is_file()
    }
    assert files == WINDOWS_FILES
    verify, install = [c for c in runtime.commands if c[0] == "python3"][:2]
    assert (verify[3], install[3]) == ("verify", "install")
    assert install[7] == WINDOWS_TARGET
    assert set(json.loads(install[8])) == WINDOWS_FILES
    assert all(not source.exists() for source in runtime.uploads)


def test_codex_version_environment_keeps_profile_temporary():
    home = guest_temp_path("opencuria-codex-version-x")
    linux = {"HOME": home, "CODEX_HOME": home, "PATH": "/usr/bin:/bin"}
    assert codex.version_environment(TARGET, home) == linux
    windows = codex.version_environment(WINDOWS_TARGET, home)
    assert windows == {
        **linux,
        "USERPROFILE": home,
        "APPDATA": home,
        "LOCALAPPDATA": home,
        "TEMP": home,
        "TMP": home,
    }


@pytest.fixture
def cygwin_runtime(monkeypatch):
    """Simulate MSYS2 Python: runtime DLL lookup, -2 AT_FDCWD, NTFS modes."""
    loaded = []
    real = ctypes.CDLL

    def cdll(name, *args, **kwargs):
        loaded.append(name)
        if name == "msys-2.0.dll":
            return real(None, *args, **kwargs)
        raise OSError(f"{name}: cannot open shared object file")

    monkeypatch.setattr(codex, "cygwin_runtime", lambda: True)
    monkeypatch.setattr(codex.ctypes, "CDLL", cdll)
    return loaded


def test_cygwin_publication_uses_the_runtime_dll_renameat2(tmp_path, cygwin_runtime):
    stage, final = tmp_path / "stage", tmp_path / "final"
    stage.mkdir()
    (stage / "new").write_text("new")
    codex.publish_directory(stage, final)
    assert cygwin_runtime == ["msys-2.0.dll"]
    assert (final / "new").read_text() == "new"
    assert not stage.exists()


@pytest.mark.parametrize("existing", ["empty", "poisoned"])
def test_cygwin_publication_never_replaces_existing_directory(
    tmp_path, cygwin_runtime, existing
):
    final = tmp_path / "final"
    final.mkdir()
    if existing == "poisoned":
        (final / "poison").write_text("keep")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "new").write_text("new")
    with pytest.raises(ValueError, match="already exists"):
        codex.publish_directory(stage, final)
    assert (stage / "new").exists()
    assert not (final / "new").exists()


def test_cygwin_publication_fails_closed_without_renameat2(tmp_path, monkeypatch):
    def cdll(name, *args, **kwargs):
        raise OSError(f"{name}: cannot open shared object file")

    monkeypatch.setattr(codex, "cygwin_runtime", lambda: True)
    monkeypatch.setattr(codex.ctypes, "CDLL", cdll)
    stage, final = tmp_path / "stage", tmp_path / "final"
    stage.mkdir()
    with pytest.raises(OSError, match="renameat2 is unavailable"):
        codex.publish_directory(stage, final)
    assert stage.exists()
    assert not final.exists()


def _ntfs_like_install(tmp_path):
    """A correct install as NTFS reports it: writable dirs, no exec bits."""
    root = tmp_path / "installed"
    hashes = {}
    for directory in codex.DIRECTORIES:
        (root / directory).mkdir(parents=True)
    for name in sorted(WINDOWS_FILES):
        data = name.encode()
        (root / name).write_bytes(data)
        (root / name).chmod(0o444)
        hashes[name] = hashlib.sha256(data).hexdigest()
    return root, hashes


def test_ntfs_verification_accepts_synthesized_modes_but_not_changes(
    tmp_path, monkeypatch
):
    root, hashes = _ntfs_like_install(tmp_path)
    with pytest.raises(codex.InvalidInstallationError, match="wrong_mode"):
        codex.verify_tree(root, hashes)  # Strict POSIX modes on Linux.
    monkeypatch.setattr(codex, "cygwin_runtime", lambda: True)
    codex.verify_tree(root, hashes)
    helper = root / "codex-path/rg.exe"
    helper.chmod(0o644)
    with pytest.raises(codex.InvalidInstallationError, match="wrong_mode"):
        codex.verify_tree(root, hashes)
    helper.chmod(0o444)
    os.link(helper, tmp_path / "second-link")
    with pytest.raises(codex.InvalidInstallationError, match="wrong_type"):
        codex.verify_tree(root, hashes)
    (tmp_path / "second-link").unlink()
    (root / "bin" / "extra.exe").write_bytes(b"x")
    with pytest.raises(codex.InvalidInstallationError, match="extra_file"):
        codex.verify_tree(root, hashes)
    (root / "bin" / "extra.exe").unlink()
    helper.chmod(0o644)
    helper.write_bytes(b"poisoned")
    helper.chmod(0o444)
    with pytest.raises(codex.InvalidInstallationError) as changed:
        codex.verify_tree(root, hashes)
    assert (changed.value.reason, changed.value.relative, changed.value.found) == (
        "hash_mismatch",
        "codex-path/rg.exe",
        hashlib.sha256(b"poisoned").hexdigest(),
    )


def test_verify_tree_requires_hashes_of_a_complete_target_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(codex, "cygwin_runtime", lambda: True)
    root, hashes = _ntfs_like_install(tmp_path)
    helper = root / "codex-resources/codex-windows-sandbox-setup.exe"
    helper.unlink()
    del hashes["codex-resources/codex-windows-sandbox-setup.exe"]
    with pytest.raises(ValueError, match="Incomplete"):
        codex.verify_tree(root, hashes)
