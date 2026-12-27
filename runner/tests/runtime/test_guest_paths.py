"""Guest temporary paths live in the guest's /tmp, never in the runner's."""

from __future__ import annotations

import tempfile
from pathlib import PurePosixPath

from src.runtime import guest_launcher, guest_paths
from src.runtime.guest_paths import GUEST_TMP, guest_control_path, guest_temp_path


def test_guest_temp_paths_join_the_guest_tmp_directory():
    assert PurePosixPath(guest_temp_path("upload-1")).parts == ("/", "tmp", "upload-1")
    assert guest_temp_path("a/b") == f"{GUEST_TMP}/a/b"


def test_guest_paths_ignore_the_runner_hosts_temp_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)

    assert tempfile.gettempdir() == str(tmp_path)
    assert PurePosixPath(guest_temp_path("x")).parent == PurePosixPath(GUEST_TMP)
    assert not guest_temp_path("x").startswith(str(tmp_path))


def test_control_paths_are_fixed_and_never_show_or_follow_the_name(monkeypatch):
    # Closes of later runners must find what this one started.
    monkeypatch.setattr(guest_paths, "GUEST_CONTROL_ROOT", guest_launcher.CONTROL_ROOT)
    empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

    assert guest_control_path("") == f"/run/opencuria/streams/{empty}"
    assert guest_control_path("a") != guest_control_path("b")
    assert PurePosixPath(guest_control_path("../../x")).parent == PurePosixPath(
        "/run/opencuria/streams"
    )
