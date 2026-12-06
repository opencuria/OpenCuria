"""Git RPC trust boundary: request envelope, argument allow-list and auth."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.guest_paths import guest_temp_path
from src.service import WorkspaceService
from src.services.git.commands import GIT_ASKPASS_SCRIPT_BODY
from src.services.git.protocol import GitResult
from tests.services.git.conftest import GitWorkspace
from tests.support.git import (
    FakeGitRuntime,
    git,
    git_service,
    make_repo,
    unwrap_git_exec_argv,
)
from tests.support.interface import make_interface

ASKPASS = guest_temp_path("opencuria-git-askpass-TEST.sh")


@pytest.fixture
def transport(tmp_path, tmp_path_factory):
    """Wire the production interface to a service over a scratch workspace."""
    make_repo(tmp_path / "repo")
    runtime = FakeGitRuntime(tmp_path)
    settings = RunnerSettings(state_dir=str(tmp_path_factory.mktemp("state")))
    service = WorkspaceService(runtime=runtime, settings=settings)
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id, instance_id="instance-1", status="running"
    )
    interface = make_interface(service, settings)
    interface._sio.emit = AsyncMock()
    handlers = interface._sio.handlers["/"]
    return interface, service, runtime, str(workspace_id), handlers


def _request(
    workspace_id: str, request_id: str | None = "git-1", **fields: object
) -> dict[str, object]:
    return {
        "workspace_id": workspace_id,
        "request_id": request_id,
        "operation": "working_diff",
        "repo_path": "/workspace/repo",
        "args": {},
        **fields,
    }


async def _blocked_service(service: WorkspaceService) -> asyncio.Event:
    started = asyncio.Event()

    async def blocked(*args: object, **kwargs: object) -> GitResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("the blocked operation resumed")

    service.git.execute_git_operation = blocked
    return started


async def test_operation_result_echoes_the_request(transport) -> None:
    interface, _, _, workspace_id, handlers = transport
    await handlers["git:operation"](_request(workspace_id))
    await interface._running_tasks["git:git-1"]

    event, payload = interface._sio.emit.await_args.args
    assert event == "git:operation_result"
    assert (payload["request_id"], payload["workspace_id"], payload["ok"]) == (
        "git-1",
        workspace_id,
        True,
    )
    assert "diff" in payload
    assert interface._running_tasks == {}


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        (
            {"workspace_id": "not-a-uuid", "operation": "list_repos"},
            "invalid_workspace_id",
        ),
        ({"operation": None}, "invalid_request"),
        ({"operation": "rm -rf"}, "unknown_operation"),
        ({"args": ["history_limit", 2]}, "invalid_argument"),
        ({"repo_path": {"path": "/workspace/repo"}}, "invalid_argument"),
    ],
)
async def test_invalid_envelopes_get_structured_errors(transport, fields, code) -> None:
    interface, _, runtime, workspace_id, handlers = transport
    request = {**_request(workspace_id), **fields}
    if request["operation"] is None:
        del request["operation"]

    await handlers["git:operation"](request)

    event, payload = interface._sio.emit.await_args.args
    assert (event, payload["ok"], payload["code"]) == (
        "git:operation_result",
        False,
        code,
    )
    assert payload["request_id"] == "git-1"
    assert runtime.calls == []
    assert interface._running_tasks == {}


async def test_requests_without_request_id_are_only_logged(transport) -> None:
    interface, _, _, workspace_id, handlers = transport
    for request_id in (None, "", "   "):
        request = _request(workspace_id, request_id=request_id)
        if request_id is None:
            del request["request_id"]
        await handlers["git:operation"](request)
    interface._sio.emit.assert_not_awaited()
    assert interface._running_tasks == {}


async def test_duplicate_request_id_conflicts_and_cancel_emits_nothing(
    transport,
) -> None:
    interface, service, _, workspace_id, handlers = transport
    started = await _blocked_service(service)
    await handlers["git:operation"](
        _request(workspace_id, "git-dup", operation="fetch")
    )
    first = interface._running_tasks["git:git-dup"]
    await asyncio.wait_for(started.wait(), 1)

    await handlers["git:operation"](
        _request(workspace_id, "git-dup", operation="fetch")
    )
    assert interface._running_tasks["git:git-dup"] is first
    _, payload = interface._sio.emit.await_args.args
    assert (payload["code"], payload["operation"]) == ("conflict", "fetch")

    for empty in ({"request_id": ""}, {}):
        await handlers["harness:cancel"](empty)
    assert interface._running_tasks["git:git-dup"] is first
    await handlers["harness:cancel"]({"request_id": "git-dup"})
    with pytest.raises(asyncio.CancelledError):
        await first
    assert interface._running_tasks == {}
    interface._sio.emit.assert_awaited_once()


async def test_result_cannot_override_echo_keys(transport) -> None:
    interface, service, _, workspace_id, handlers = transport
    service.git.execute_git_operation = AsyncMock(
        return_value={
            "ok": True,
            "workspace_id": str(uuid.uuid4()),
            "request_id": "evil",
            "operation": "push",
        }
    )
    await handlers["git:operation"](_request(workspace_id, "git-echo"))
    await interface._running_tasks["git:git-echo"]

    _, payload = interface._sio.emit.await_args.args
    assert (payload["request_id"], payload["workspace_id"], payload["operation"]) == (
        "git-echo",
        workspace_id,
        "working_diff",
    )


async def test_unknown_or_unsafe_args_are_rejected_before_any_guest_command(
    ws: GitWorkspace,
) -> None:
    repo = make_repo(ws.root / "repo")
    git(repo, "config", "--unset", "user.name")
    git(repo, "config", "--unset", "user.email")
    cases = [
        ("list_repos", None, {"bogus": 1}),
        ("repo_history", "repo", {"history_limit": 2, "bogus": 1}),
        (
            "working_diff",
            "repo",
            {"env": {"GITHUB_TOKEN": "ghp_x", "GIT_CONFIG_COUNT": "1"}},
        ),
        ("commit_details", "repo", {"commit": "abc123", "hash": "abc123"}),
        ("stage", "repo", {"paths": ["a"], "path": ["b"]}),
        ("commit", "repo", {"message": "m", "message_b64": "bQ=="}),
        ("fetch", "repo", {"remote": "origin", "branch": "main"}),
        ("pull", "repo", {"branch": "main"}),
        ("push", "repo", {"remote": "origin", "branch": "main"}),
        ("rename_branch", "repo", {"new_branch": "a", "new": "b"}),
        ("merge_current_into", "repo", {"target": "a", "branch": "b"}),
        ("merge_abort", "repo", {"force": True}),
        ("stash_drop", "repo", {"stash": "stash@{0}", "env": {}}),
    ]
    for operation, repo_arg, args in cases:
        result = await ws.op(operation, repo_arg, **args)
        assert result.get("code") == "invalid_argument", (operation, args, result)
    assert ws.runtime.calls == []

    (ws.root / "repo" / "a.txt").write_text("a\n")
    await ws.op("stage", paths=["a.txt"])
    for name, email in (
        ("bad\nname", "t@example.com"),
        ("T", "bad\n@example.com"),
        ("x" * 256, "t@example.com"),
        ("T", "no-at-sign"),
    ):
        start = len(ws.runtime.calls)
        result = await ws.op(
            "commit", message="m", author_name=name, author_email=email
        )
        assert result["code"] == "invalid_argument"
        assert not any("commit" in argv for argv in ws.argv_since(start))


class TokenRuntime(FakeGitRuntime):
    """A workspace whose credential file holds a GitHub token."""

    def __init__(self, root) -> None:
        super().__init__(root)
        self.created: list[str] = []
        self.removed: list[str] = []

    async def exec_command_wait(
        self, instance_id, command, workdir=None, env=None, *, max_output: int
    ):
        argv = [str(c) for c in command]
        if unwrap_git_exec_argv(argv) is None and argv[:2] == ["sh", "-c"]:
            self.calls.append((argv, workdir, dict(env or {})))
            if "mktemp" in argv[2]:
                self.created.append(argv[2])
                return 0, ASKPASS + "\n"
            return 0, ""  # credential file and token probes succeed
        if argv[:2] == ["rm", "-f"]:
            self.removed.extend(argv[2:])
        return await super().exec_command_wait(
            instance_id, command, workdir, env, max_output=max_output
        )


async def test_token_reaches_git_only_through_a_temporary_askpass(tmp_path) -> None:
    make_repo(tmp_path / "repo")
    runtime = TokenRuntime(tmp_path)
    service, workspace_id = git_service(runtime)

    assert (
        await service.execute_git_operation(
            workspace_id, "working_diff", "/workspace/repo", {}
        )
    )["ok"]

    assert len(runtime.created) == 1
    assert GIT_ASKPASS_SCRIPT_BODY.split(";;")[0][:40] in runtime.created[0]
    assert runtime.removed == [ASKPASS]
    git_envs = [env for argv, _, env in runtime.calls if unwrap_git_exec_argv(argv)]
    assert git_envs
    assert all(env["GIT_ASKPASS"] == ASKPASS for env in git_envs)
    assert not any("SSH_ASKPASS" in env for _, _, env in runtime.calls)
    assert not any("GITHUB_TOKEN=" in " ".join(argv) for argv, _, _ in runtime.calls)


@pytest.mark.parametrize(
    ("exit_code", "output", "missing"),
    [
        (127, "git: command not found\n", True),
        (0, "warning: path 'not found notes.txt' has no upstream\n", False),
        (1, "error: path 'not found notes.txt' did not match\n", False),
    ],
)
async def test_only_exit_127_means_git_is_missing(
    exit_code: int, output: str, missing: bool
) -> None:
    async def exec_command_wait(
        instance_id, command, workdir=None, env=None, *, max_output: int
    ):
        inner = unwrap_git_exec_argv(command) or command
        if inner[:1] == ["git"]:
            return exit_code, output
        if inner[:2] == ["realpath", "-m"]:
            return 0, inner[2] + "\n"
        return 0, ""

    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = exec_command_wait
    runtime.is_transport_failure = lambda error: False
    service, workspace_id = git_service(runtime)

    result = await service.execute_git_operation(
        workspace_id, "working_diff", "/workspace/repo", {}
    )

    assert (result.get("code") == "missing_git") is missing
