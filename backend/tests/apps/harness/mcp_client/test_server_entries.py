"""Tests for resolving plugin MCP servers into unopened run connections."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import RunnerAccessorError, WorkspaceAccessor
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.server_entries import (
    SERVER_FAILURES,
    ServerEntry,
    is_computer_use,
    new_connection,
    open_server_connection,
    record_skip,
    resolve_server_entries,
    skips_for_log,
)
from apps.plugins.services.runtime import PluginCredentialConfigError
from apps.plugins.services.runtime_snapshot import (
    EffectivePluginSnapshot,
    McpServerGuestOverride,
    PluginMcpServerSnapshot,
    PluginRequirementSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


def _server(slug: str, **fields: Any) -> PluginMcpServerSnapshot:
    return PluginMcpServerSnapshot(
        id=uuid.uuid4(),
        name=slug.title(),
        slug=slug,
        transport=fields.pop("transport", "stdio"),
        command=fields.pop("command", slug),
        **fields,
    )


def _plugin(
    slug: str,
    *servers: PluginMcpServerSnapshot,
    requirements: tuple[PluginRequirementSnapshot, ...] = (),
) -> EffectivePluginSnapshot:
    return EffectivePluginSnapshot(
        id=uuid.uuid4(),
        name=slug.title(),
        slug=slug,
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=servers,
        requirements=requirements,
    )


def _requirement(key: str, credential_type: str = "env") -> PluginRequirementSnapshot:
    return PluginRequirementSnapshot(
        id=uuid.uuid4(),
        key=key,
        required=True,
        description="",
        service_id=uuid.uuid4(),
        service_slug=key,
        credential_type=credential_type,
    )


def _prepared(
    *plugins: EffectivePluginSnapshot,
    plaintexts: dict[uuid.UUID, dict[str, str]] | None = None,
    oauth: dict[uuid.UUID, uuid.UUID] | None = None,
) -> PreparedPluginRuntime:
    return PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), plugins=plugins
        ),
        plaintexts=plaintexts or {},
        oauth_credentials=oauth or {},
    )


def test_record_skip_keeps_the_type_and_a_short_first_line() -> None:
    skipped: list[dict[str, str]] = []
    record_skip(
        skipped,
        plugin="p",
        server="s",
        error=RuntimeError("bad path\nSECRET=stdout tail " + "x" * 300),
    )
    record_skip(skipped, plugin="p", server="t", error=TimeoutError())
    note = skipped[0]["error"]
    assert note.startswith("RuntimeError: skipped (bad path")
    assert "SECRET" not in note
    assert len(note) <= len("RuntimeError: skipped ()") + 200
    assert skipped[1] == {
        "plugin": "p",
        "server": "t",
        "error": "TimeoutError: skipped",
        "error_type": "TimeoutError",
    }


def test_skips_reach_the_logs_without_their_notes() -> None:
    skipped: list[dict[str, str]] = []

    with rendered_logs() as logs:
        try:
            raise RuntimeError(f"spawn {SECRET}")
        except RuntimeError as error:
            record_skip(skipped, plugin="p", server="s", error=error)

    assert SECRET in skipped[0]["error"]
    logs.assert_secret_safe("mcp_server_skipped")
    assert logs.event("mcp_server_skipped")["error_type"] == "RuntimeError"
    assert skips_for_log(skipped) == [
        {"plugin": "p", "server": "s", "error_type": "RuntimeError"}
    ]


def test_computer_use_is_the_desktop_kind_or_the_builtin_repl() -> None:
    plugin = _plugin("computer-use")
    assert is_computer_use(plugin, _server("cua_repl"))
    assert not is_computer_use(plugin, _server("other"))
    assert not is_computer_use(_plugin("custom"), _server("cua_repl"))
    managed = _server("repl", tool_policy={"desktop_kind": "computeruse"})
    assert is_computer_use(_plugin("custom"), managed)


def test_entries_render_credentials_and_apply_guest_overrides() -> None:
    server = _server(
        "cli",
        args=("--linux",),
        env={"TOKEN": "{{credential.token}}", "MODE": "fast"},
        guest_overrides={"windows": McpServerGuestOverride(args=("--win",))},
    )
    plugin = _plugin("ops", server, requirements=(_requirement("token"),))
    prepared = _prepared(plugin, plaintexts={plugin.id: {"token": "s3cret"}})
    skipped: list[dict[str, str]] = []
    (entry,) = resolve_server_entries(prepared, "windows", skipped)
    assert skipped == []
    assert entry.plugin is plugin
    assert entry.server.args == ("--win",)
    assert entry.env == {"TOKEN": "s3cret", "MODE": "fast"}
    assert entry.headers == {}
    assert "s3cret" not in repr(entry)
    (linux,) = resolve_server_entries(prepared, "linux", [])
    assert linux.server.args == ("--linux",)


def test_servers_unavailable_on_the_guest_are_skipped() -> None:
    blocked = _server(
        "mac-only",
        guest_overrides={"windows": McpServerGuestOverride(unavailable="No Windows")},
    )
    plugin = _plugin("ops", blocked, _server("cli"))
    skipped: list[dict[str, str]] = []
    entries = resolve_server_entries(_prepared(plugin), "windows", skipped)
    assert [entry.server.slug for entry in entries] == ["cli"]
    assert skipped == [
        {
            "plugin": "ops",
            "server": "mac-only",
            "error": "McpServerUnavailableError: skipped (No Windows)",
            "error_type": "McpServerUnavailableError",
        }
    ]


def test_oauth_servers_need_a_connected_credential() -> None:
    connected = _server("crm", transport="streamable_http", auth_type="oauth")
    disconnected = _server("mail", transport="streamable_http", auth_type="oauth")
    credential = uuid.uuid4()
    plugin = _plugin("sales", connected, disconnected)
    skipped: list[dict[str, str]] = []
    entries = resolve_server_entries(
        _prepared(plugin, oauth={connected.id: credential}), "linux", skipped
    )
    assert [(entry.server.slug, entry.oauth_credential_id) for entry in entries] == [
        ("crm", credential)
    ]
    assert skipped[0]["server"] == "mail"
    assert "disconnected" in skipped[0]["error"]


def test_misconfigured_credentials_fail_the_resolution() -> None:
    plugin = _plugin("ops", _server("cli", env={"T": "{{credential.unknown}}"}))
    with pytest.raises(PluginCredentialConfigError, match="unknown credential"):
        resolve_server_entries(_prepared(plugin), "linux", [])


def test_new_connection_copies_the_rendered_configuration() -> None:
    server = _server(
        "cli",
        args=("-v",),
        cwd="",
        startup_timeout_seconds=0,
        request_timeout_seconds=7,
        tool_policy={"read_only": True},
    )
    plugin = _plugin("ops", server)
    entry = ServerEntry(plugin, server, env={"A": "1"}, headers={"H": "2"})
    workspace, organization = uuid.uuid4(), uuid.uuid4()
    context: dict[str, object] = {"session_id": "s"}
    connection = new_connection(
        entry, workspace_id=workspace, organization_id=organization, run_context=context
    )
    assert connection.command == ["cli", "-v"]
    assert connection.cwd == "/workspace"
    assert (connection.plugin_slug, connection.server_slug) == ("ops", "cli")
    assert (connection.workspace_id, connection.organization_id) == (
        workspace,
        organization,
    )
    assert connection.startup_timeout_seconds == 30
    assert connection.request_timeout_seconds == 7
    assert connection.tool_policy == {"read_only": True}
    entry.env["A"] = "changed"
    context["session_id"] = "other"
    assert connection.env == {"A": "1"}
    assert connection.run_context == {"session_id": "s"}


def test_http_connections_have_no_command() -> None:
    server = _server("web", transport="SSE", url="https://mcp.example/sse")
    entry = ServerEntry(_plugin("ops", server), server, env={}, headers={})
    connection = new_connection(
        entry, workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), run_context={}
    )
    assert connection.command == []
    assert connection.url == "https://mcp.example/sse"
    assert connection.request_timeout_seconds == 60
    upper = _server("cli", transport="STDIO", args=("-q",))
    stdio = new_connection(
        ServerEntry(_plugin("ops", upper), upper, env={}, headers={}),
        workspace_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        run_context={},
    )
    assert stdio.command == ["cli", "-q"]


class _ArtifactAccessor(FakeAccessor):
    def __init__(self, answer: dict[str, Any]) -> None:
        super().__init__("w")
        self.answer = answer
        self.requests: list[tuple[str, str]] = []

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        self.requests.append((artifact_id, version))
        return self.answer


def _recording_connection(
    monkeypatch: pytest.MonkeyPatch, server: PluginMcpServerSnapshot
) -> tuple[McpServerConnection, list[WorkspaceAccessor]]:
    opened: list[WorkspaceAccessor] = []

    async def record_open(accessor: WorkspaceAccessor) -> None:
        opened.append(accessor)

    entry = ServerEntry(_plugin("ops", server), server, env={}, headers={})
    connection = new_connection(
        entry, workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), run_context={}
    )
    monkeypatch.setattr(connection, "open", record_open)
    return connection, opened


async def test_runtime_artifact_path_replaces_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _server(
        "repl", args=("--stdio",), runtime_artifact={"id": "cua", "version": "1.2"}
    )
    connection, opened = _recording_connection(monkeypatch, server)
    accessor = _ArtifactAccessor({"path": "/opt/cua/bin/repl"})
    await open_server_connection(connection, server, accessor)
    assert accessor.requests == [("cua", "1.2")]
    assert connection.command == ["/opt/cua/bin/repl", "--stdio"]
    assert opened == [accessor]


@pytest.mark.parametrize("answer", [{}, {"path": ""}, {"path": 3}])
async def test_runtime_artifact_without_a_path_is_unhealthy(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    server = _server("repl", runtime_artifact={"id": "cua", "version": "1"})
    connection, opened = _recording_connection(monkeypatch, server)
    with pytest.raises(McpServerHealthError, match="runtime artifact has no path"):
        await open_server_connection(connection, server, _ArtifactAccessor(answer))
    assert opened == []


async def test_servers_without_an_artifact_open_their_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _server("cli")
    connection, opened = _recording_connection(monkeypatch, server)
    accessor = _ArtifactAccessor({})
    await open_server_connection(connection, server, accessor)
    assert connection.command == ["cli"]
    assert accessor.requests == []
    assert opened == [accessor]


def test_server_failures_cover_runner_and_health_errors() -> None:
    assert issubclass(RunnerAccessorError, SERVER_FAILURES)
    assert issubclass(McpServerHealthError, SERVER_FAILURES)
    assert not issubclass(TypeError, SERVER_FAILURES)
