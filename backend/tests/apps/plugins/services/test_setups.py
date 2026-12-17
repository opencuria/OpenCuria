"""Plugin setups: the jobs a workspace needs, their stamps, requests and runs.

A job exists for each effective plugin with a setup script for the
workspace's guest OS. Its stamp hashes the script, the setting values the
script gets and the workspace image, so a change of any of them makes the
setup due again. Requests mark jobs due unless they are ready for their
stamp; claims and finishes record runs; status, settled, reset and drop
report and forget them. A workspace of another organization is refused.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

import pytest

from apps.accounts.models import User
from apps.organizations.models import Organization
from apps.plugins.models import Plugin, PluginSetting, WorkspacePluginActivation
from apps.plugins.repositories.setups import WorkspacePluginSetupRepository
from apps.plugins.services.effective import PluginCredentialConfigError
from apps.plugins.services.setups import (
    CLAIM_GRACE,
    MAX_SETUP_LOG_CHARS,
    PluginSetupService,
    SetupJob,
    tail,
)
from apps.runners.models.workspaces import Workspace
from tests.apps.plugins.factories import without_core_plugins
from tests.apps.runners.factories import (
    create_image,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

pytestmark = pytest.mark.django_db


@dataclass
class Setup:
    """An organization, a workspace owner and their workspace."""

    org: Organization
    owner: User
    workspace: Workspace

    def plugin(self, name: str, *, linux: str = "", windows: str = "") -> Plugin:
        """Create a personal plugin of the owner, enabled in the workspace."""
        plugin = Plugin.objects.create(
            owner=self.owner,
            name=name,
            slug=f"setup-{name.lower()}",
            setup_script_linux=linux,
            setup_script_windows=windows,
            setup_timeout_seconds=120,
        )
        WorkspacePluginActivation.objects.create(
            workspace=self.workspace, plugin=plugin
        )
        return plugin

    def jobs(self) -> list[SetupJob]:
        return PluginSetupService().jobs(self.workspace, self.org.id)

    def job(self, plugin: Plugin) -> SetupJob:
        job = PluginSetupService().job(self.workspace, self.org.id, plugin.id)
        assert job is not None
        return job


@pytest.fixture
def setup() -> Setup:
    org = create_org()
    without_core_plugins(org)
    owner = create_user()
    workspace = create_workspace(runner=create_runner(org), created_by=owner)
    return Setup(org, owner, workspace)


def _set_values(setup: Setup, plugin: Plugin, values: dict[str, str]) -> None:
    WorkspacePluginActivation.objects.filter(
        workspace=setup.workspace, plugin=plugin
    ).update(setting_values=values)


def _ready(job: SetupJob) -> None:
    service = PluginSetupService()
    assert service.claim(job)
    assert service.finish(job, exit_code=0, log_text="installed")


def test_jobs_cover_effective_plugins_with_a_script_for_the_guest(
    setup: Setup,
) -> None:
    tools = setup.plugin("Tools", linux="apt-get install -y jq\n")
    PluginSetting.objects.create(
        plugin=tools, key="region", label="Region", default="eu", position=0
    )
    PluginSetting.objects.create(
        plugin=tools, key="project", label="Project", position=1
    )
    _set_values(setup, tools, {"region": "us"})
    windows_only = setup.plugin("Windows", windows="choco install jq")
    setup.plugin("Plain")
    Plugin.objects.create(
        owner=setup.owner, name="Off", slug="setup-off", setup_script_linux="true"
    )

    jobs = setup.jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert (job.workspace_id, job.plugin_id, job.plugin_name, job.plugin_slug) == (
        setup.workspace.id,
        tools.id,
        "Tools",
        "setup-tools",
    )
    assert (job.guest_os, job.script, job.timeout_seconds) == (
        "linux",
        "apt-get install -y jq\n",
        120,
    )
    assert job.env == {
        "OPENCURIA_SETTING_REGION": "us",
        "OPENCURIA_SETTING_PROJECT": "",
    }
    assert re.fullmatch(r"[0-9a-f]{64}", job.stamp)
    assert (
        job.lease
        == job.timeout_seconds * CLAIM_GRACE / CLAIM_GRACE.total_seconds() + CLAIM_GRACE
    )
    assert (
        PluginSetupService().job(setup.workspace, setup.org.id, windows_only.id) is None
    )


def test_stamp_follows_script_setting_values_and_image(setup: Setup) -> None:
    tools = setup.plugin("Tools", linux="make install")
    first = setup.job(tools).stamp

    _set_values(setup, tools, {"region": "us"})
    assert setup.job(tools).stamp == first, "values of undeclared settings are ignored"

    PluginSetting.objects.create(plugin=tools, key="region", label="Region")
    with_setting = setup.job(tools).stamp
    _set_values(setup, tools, {"region": "eu"})
    assert len({first, with_setting, setup.job(tools).stamp}) == 3

    Plugin.objects.filter(id=tools.id).update(setup_script_linux="make install-all")
    changed_script = setup.job(tools).stamp
    setup.workspace.base_image_instance = create_image(
        setup.workspace.runner, setup.owner
    )
    setup.workspace.save(update_fields=["base_image_instance"])
    assert len({first, with_setting, changed_script, setup.job(tools).stamp}) == 4


def test_request_marks_jobs_due_unless_ready(setup: Setup) -> None:
    service = PluginSetupService()
    tools, lint = setup.plugin("Tools", linux="a"), setup.plugin("Lint", linux="b")

    due = service.request(setup.workspace, setup.org.id, plugin_ids={tools.id})
    assert [job.plugin_id for job in due] == [tools.id]
    assert [row.plugin_id for row in service.due_rows()] == [tools.id]

    _ready(setup.job(tools))
    assert [
        job.plugin_id for job in service.request(setup.workspace, setup.org.id)
    ] == [lint.id]
    assert [
        job.plugin_id for job in service.request(setup.workspace, setup.org.id)
    ] == [lint.id]
    forced = service.request(setup.workspace, setup.org.id, force=True)
    assert {job.plugin_id for job in forced} == {tools.id, lint.id}
    row = service.state(setup.job(tools))
    assert row is not None
    assert row.status == "pending"


def test_request_drops_setups_no_longer_needed(setup: Setup) -> None:
    service = PluginSetupService()
    tools = setup.plugin("Tools", linux="a")
    service.request(setup.workspace, setup.org.id)
    Plugin.objects.filter(id=tools.id).update(setup_script_linux="")

    assert service.request(setup.workspace, setup.org.id) == []
    assert WorkspacePluginSetupRepository.for_workspace(setup.workspace.id) == {}


def test_claim_and_finish_record_the_run(setup: Setup) -> None:
    service = PluginSetupService()
    tools = setup.plugin("Tools", linux="a")
    job = setup.job(tools)

    assert service.claim(job)
    assert not service.claim(job)
    assert service.blocked_plugin_ids(setup.workspace, [tools]) == {tools.id}
    assert not service.settled(setup.workspace.id, {tools.id})
    assert service.finish(job, exit_code=0, log_text="ok")
    assert service.blocked_plugin_ids(setup.workspace, [tools]) == set()
    assert service.settled(setup.workspace.id, {tools.id, uuid.uuid4()})

    assert service.claim(job)
    long_log = "x" * (MAX_SETUP_LOG_CHARS + 10)
    assert not service.finish(job, exit_code=3, log_text=long_log)
    row = service.state(job)
    assert row is not None
    assert (row.status, row.exit_code, row.attempts) == ("failed", 3, 2)
    assert row.log == tail(long_log)
    assert service.blocked_plugin_ids(setup.workspace, [tools]) == {tools.id}


def test_tail_keeps_the_end_of_long_logs() -> None:
    assert tail("short") == "short"
    long_log = "a" * 10 + "b" * MAX_SETUP_LOG_CHARS

    assert tail(long_log) == "…\n" + "b" * MAX_SETUP_LOG_CHARS


def test_status_reports_whether_the_row_is_current(setup: Setup) -> None:
    service = PluginSetupService()
    tools = setup.plugin("Tools", linux="a")
    setup.plugin("Plain")

    (before,) = service.status(setup.workspace, setup.org.id)
    assert (before.plugin_name, before.status, before.current) == (
        "Tools",
        "pending",
        False,
    )

    _ready(setup.job(tools))
    (ready,) = service.status(setup.workspace, setup.org.id)
    assert (ready.status, ready.current, ready.log, ready.exit_code) == (
        "ready",
        True,
        "installed",
        0,
    )
    assert ready.finished_at is not None

    Plugin.objects.filter(id=tools.id).update(setup_script_linux="b")
    (stale,) = service.status(setup.workspace, setup.org.id)
    assert (stale.status, stale.current, stale.log) == ("pending", False, "installed")


def test_reset_and_drop_forget_setups(setup: Setup) -> None:
    service = PluginSetupService()
    tools = setup.plugin("Tools", linux="a")
    _ready(setup.job(tools))

    service.reset(setup.workspace.id)
    assert service.blocked_plugin_ids(setup.workspace, [tools]) == {tools.id}
    assert [
        job.plugin_id for job in service.request(setup.workspace, setup.org.id)
    ] == [tools.id]

    service.drop(setup.workspace.id, tools.id)
    assert service.state(setup.job(tools)) is None


def test_jobs_refuse_a_workspace_of_another_organization(setup: Setup) -> None:
    setup.plugin("Tools", linux="a")

    with pytest.raises(PluginCredentialConfigError, match="organization mismatch"):
        PluginSetupService().jobs(setup.workspace, create_org().id)
    with pytest.raises(PluginCredentialConfigError):
        PluginSetupService().request(setup.workspace, create_org().id)
