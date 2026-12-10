"""In-memory workspace state and the credential material a workspace keeps."""

from __future__ import annotations

import uuid
from datetime import timezone

import pytest

from src.models import (
    CredentialFile,
    DesktopSession,
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceInfo,
    WorkspaceSetup,
)

WORKSPACE = uuid.UUID(int=61)
FILE: CredentialFile = {"target_path": "~/.netrc", "mode": 0o600, "content": "x"}


def test_credentials_without_material_are_empty():
    assert WorkspaceCredentials().empty
    assert WorkspaceCredentials(env_vars={}, files=[], ssh_keys=[]).empty


@pytest.mark.parametrize(
    "credentials",
    [
        WorkspaceCredentials(env_vars={"GH_TOKEN": "x"}),
        WorkspaceCredentials(files=[FILE]),
        WorkspaceCredentials(ssh_keys=["ssh-ed25519 AAAA"]),
    ],
)
def test_any_material_makes_credentials_non_empty(credentials):
    assert not credentials.empty


def test_new_workspaces_start_without_credentials_or_repositories():
    creation = WorkspaceCreation(base_image_path=None)

    assert creation.repos == []
    assert creation.setup.credentials.empty
    assert creation.setup.resources.vcpus is None
    assert creation.setup.guest_os is None


def test_mutable_defaults_are_never_shared():
    first, second = WorkspaceCreation(None), WorkspaceCreation(None)
    first.repos.append("https://example.test/repo.git")
    one = DesktopSession(WORKSPACE, "instance")
    one.computeruse_run_ids.add("run-1")

    assert second.repos == []
    assert DesktopSession(WORKSPACE, "instance").computeruse_run_ids == set()


def test_timestamps_are_timezone_aware_utc():
    info = WorkspaceInfo(WORKSPACE, "instance", "running")
    session = DesktopSession(WORKSPACE, "instance")

    assert info.created_at.tzinfo is timezone.utc
    assert session.started_at.tzinfo is timezone.utc
    assert info.credentials_present is None


def test_a_new_desktop_session_is_an_unknown_incarnation_without_holders():
    session = DesktopSession(WORKSPACE, "instance")

    assert (session.display, session.port) == (":1", 6901)
    assert (session.generation, session.holder_count) == (0, 0)
    assert (session.viewer_held, session.mcp_active) == (False, False)


def test_credential_reprs_never_show_the_material():
    credentials = WorkspaceCredentials(
        env_vars={"TOKEN": "repr-secret-env"},
        files=[{**FILE, "content": "repr-secret-file"}],
        ssh_keys=["repr-secret-key"],
    )

    for value in (credentials, WorkspaceSetup(credentials=credentials)):
        assert "repr-secret" not in repr(value)
    assert not credentials.empty
