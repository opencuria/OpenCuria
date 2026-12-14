"""Preview keys and ports of persistent processes, and their lookups."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.domain.previews import PreviewRef, parse_preview_settings
from apps.runners.enums import ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.repositories.processes import WorkspaceProcessRepository
from apps.runners.services.previews import PreviewRegistry, PreviewTarget
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db

DOMAIN = parse_preview_settings("https://oc.test", "preview.oc.test", "")
PORTS = parse_preview_settings("http://10.0.0.5", "", "8100-8101")
OFF = parse_preview_settings("https://oc.test", "", "")


def registry(config) -> PreviewRegistry:
    return PreviewRegistry(
        processes=WorkspaceProcessRepository, configuration=lambda: config
    )


def process(workspace, name="web", *, kind="persistent", status="running"):
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name=name,
        command="npm run dev",
        kind=kind,
        status=status,
        session_id=uuid.uuid4() if kind == "temp" else None,
    )


def test_persistent_processes_get_a_stable_random_key(workspace):
    web = registry(DOMAIN).ensure(process(workspace))
    assert web.preview_key
    assert web.preview_key != "web"
    assert workspace.name not in web.preview_key
    again = registry(DOMAIN).ensure(web)
    assert again.preview_key == web.preview_key
    assert registry(DOMAIN).url(again) == f"https://{web.preview_key}.preview.oc.test/"


def test_temp_processes_and_disabled_previews_get_none(workspace):
    temp = registry(DOMAIN).ensure(process(workspace, kind="temp"))
    assert temp.preview_key is None
    off = registry(OFF).ensure(process(workspace, "api"))
    assert off.preview_key is None
    assert registry(OFF).url(off) is None


def test_port_mode_hands_out_ports_and_moves_stale_ones(workspace):
    ports = registry(PORTS)
    first = ports.ensure(process(workspace, "a", status=ProcessStatus.EXITED))
    second = ports.ensure(process(workspace, "b"))
    assert (first.preview_port, second.preview_port) == (8100, 8101)
    # All ports taken: the port of the process that stopped longest ago moves.
    third = ports.ensure(process(workspace, "c"))
    assert third.preview_port == 8100
    first.refresh_from_db()
    assert first.preview_port is None
    # Only running processes left: no port for a fourth one.
    fourth = ports.ensure(process(workspace, "d"))
    assert fourth.preview_port is None
    assert ports.url(fourth) is None
    assert ports.url(third) == "http://10.0.0.5:8100/"


def test_narrowed_ranges_release_ports_outside_them(workspace):
    web = process(workspace)
    WorkspaceProcess.objects.filter(id=web.id).update(preview_port=9000)
    web.refresh_from_db()
    assert registry(PORTS).ensure(web).preview_port == 8100


def test_previews_are_found_by_key_or_port(workspace):
    web = registry(PORTS).ensure(process(workspace))
    key = str(web.preview_key)
    target = registry(PORTS).find(PreviewRef(key=key))
    assert target == PreviewTarget(
        key=key,
        port=8100,
        process_id=web.id,
        process_name="web",
        workspace_id=workspace.id,
        organization_id=workspace.runner.organization_id,
        owner_id=workspace.created_by_id,
    )
    assert registry(PORTS).find(PreviewRef(port=8100)) == target
    assert registry(PORTS).find(PreviewRef(port=8101)) is None
    assert registry(PORTS).find(PreviewRef(key="unknownkey234567")) is None
    assert registry(PORTS).find(PreviewRef()) is None
    assert registry(PORTS).match("10.0.0.5:8100") == PreviewRef(port=8100)


def test_open_resolves_persistent_processes_by_name_or_id(runner, user):
    workspace = create_workspace(runner=runner, created_by=user)
    web = process(workspace)
    process(workspace, "helper", kind="temp")
    opened = registry(DOMAIN).open(workspace.id, "web")
    assert opened is not None
    assert opened.preview_key
    by_id = registry(DOMAIN).open(workspace.id, str(web.id))
    assert by_id is not None
    assert by_id.id == web.id
    assert registry(DOMAIN).open(workspace.id, "helper") is None
    assert registry(DOMAIN).open(uuid.uuid4(), "web") is None
