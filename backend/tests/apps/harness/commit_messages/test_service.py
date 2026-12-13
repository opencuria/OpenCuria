"""Tests for small-model commit subject suggestions."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.agents.definitions import get_agent
from apps.harness.commit_messages.service import CommitMessageService
from apps.harness.providers.base import Delta, ProviderAdapter, Usage
from common.exceptions import ConflictError
from common.utils import hash_token
from tests.apps.harness.commit_messages.diff_fixtures import STAGED, UNSTAGED

REPO = "/workspace/repo"


class CommitProvider(ProviderAdapter):
    """Answers the commit_message agent and records its prompt."""

    name = "fake"

    def __init__(self, reply: str = "fix(auth): return the right login code") -> None:
        self.reply = reply
        self.prompts: list[str] = []
        self.systems: list[str] = []

    async def chat_stream(self, model, messages, tools, opts=None):
        """Return the configured reply and remember the request."""
        self.systems.append(str(messages[0].content or ""))
        self.prompts.append(str(messages[-1].content or ""))
        assert tools in (None, [])
        yield Delta(text=self.reply, usage=Usage(1, 1, 2))


def _service(provider: ProviderAdapter) -> CommitMessageService:
    return CommitMessageService(provider_factory=lambda _org: provider)


def _fake_git(
    monkeypatch, *, diff: dict[str, Any], history: dict[str, Any] | None = None
):
    calls: list[tuple[str, dict[str, Any]]] = []

    async def run_git_operation(workspace_id, operation, *, repo_path=None, args=None):
        calls.append((operation, {"repo_path": repo_path, **(args or {})}))
        if operation == "working_diff":
            return diff
        return history or {"ok": True, "commits": []}

    fake = SimpleNamespace(
        git_operations=SimpleNamespace(
            run_git_operation=AsyncMock(side_effect=run_git_operation)
        )
    )
    monkeypatch.setattr(
        "apps.harness.commit_messages.service.get_runner_service", lambda: fake
    )
    return calls


def _configure_small_model(workspace) -> None:
    ProviderConfigService().save_config(
        organization_id=workspace.runner.organization_id,
        small_model="small-model",
    )


def test_commit_message_agent_is_text_only_on_the_small_model() -> None:
    """The hidden agent offers no tools and resolves to the small model."""
    agent = get_agent("commit_message")
    assert agent.mode == "hidden"
    assert agent.permissions == {"*": "deny", "question": "deny"}
    assert agent.model_override == "small"
    assert "subject line only" in agent.system_prompt


@pytest.mark.django_db(transaction=True)
async def test_generate_commit_message_uses_diff_and_recent_subjects(
    harness_workspace, monkeypatch
) -> None:
    """The small model sees the staged diff plus recent subjects."""
    _configure_small_model(harness_workspace)
    calls = _fake_git(
        monkeypatch,
        diff={"ok": True, "diff": {"staged": [STAGED], "unstaged": [UNSTAGED]}},
        history={"ok": True, "commits": [{"message": "feat(api): add login"}]},
    )
    provider = CommitProvider()

    message = await _service(provider).generate(
        workspace_id=harness_workspace.id,
        repo_path=REPO,
        organization_id=harness_workspace.runner.organization_id,
        user_id=harness_workspace.created_by_id,
    )

    assert message == "fix(auth): return the right login code"
    assert calls == [
        ("working_diff", {"repo_path": REPO}),
        ("repo_history", {"repo_path": REPO, "history_limit": 10}),
    ]
    assert "subject line only" in provider.systems[0]
    assert "- feat(api): add login" in provider.prompts[0]
    assert "src/auth.py" in provider.prompts[0]


@pytest.mark.django_db
def test_commit_message_rest_uses_the_real_commit_service(
    harness_workspace, monkeypatch
) -> None:
    """Exercise auth, routing, ownership, prompt generation and output together."""
    _configure_small_model(harness_workspace)
    calls = _fake_git(
        monkeypatch,
        diff={"ok": True, "diff": {"staged": [STAGED], "unstaged": [UNSTAGED]}},
        history={"ok": True, "commits": [{"message": "feat(api): add login"}]},
    )
    provider = CommitProvider('"fix(auth): return the right login code"\n')
    service = _service(provider)
    monkeypatch.setattr(
        "apps.harness.api.commit_messages.CommitMessageService", lambda: service
    )
    token = "commit-message-test-key"
    APIKey.objects.create(
        user=harness_workspace.created_by,
        name="commit-message",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[
            APIKeyPermission.WORKSPACES_GIT_READ.value,
            APIKeyPermission.HARNESS_RUN.value,
        ],
    )

    response = Client().post(
        f"/api/v1/workspaces/{harness_workspace.id}/git/commit-message/",
        data=json.dumps({"repo_path": REPO}),
        content_type="application/json",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.runner.organization_id),
    )

    assert response.status_code == 200
    assert response.json() == {"message": "fix(auth): return the right login code"}
    assert calls == [
        ("working_diff", {"repo_path": REPO}),
        ("repo_history", {"repo_path": REPO, "history_limit": 10}),
    ]
    assert "- feat(api): add login" in provider.prompts[0]
    assert "src/auth.py" in provider.prompts[0]
    assert "README.md" not in provider.prompts[0]


@pytest.mark.django_db(transaction=True)
async def test_generate_commit_message_needs_a_small_model(
    harness_workspace, monkeypatch
) -> None:
    """Without a small model nothing is read or prompted."""
    calls = _fake_git(monkeypatch, diff={"ok": True, "diff": {"staged": [STAGED]}})
    provider = CommitProvider()

    with pytest.raises(ConflictError) as exc:
        await _service(provider).generate(
            workspace_id=harness_workspace.id,
            repo_path=REPO,
            organization_id=harness_workspace.runner.organization_id,
        )

    assert exc.value.code == "small_model_missing"
    assert calls == []
    assert provider.prompts == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("diff", "reply", "code"),
    [
        ({"ok": True, "diff": {"staged": [], "unstaged": []}}, "unused", "no_changes"),
        (
            {"ok": False, "code": "not_a_repo", "message": "Not a repo"},
            "unused",
            "not_a_repo",
        ),
        ({"ok": False}, "unused", "git_failed"),
        (
            {"ok": True, "diff": {"staged": [STAGED]}},
            "```\n```",
            "empty_commit_message",
        ),
    ],
)
async def test_generate_commit_message_failures(
    harness_workspace, monkeypatch, diff, reply, code
) -> None:
    """Empty changes, runner errors and empty replies raise a coded conflict."""
    _configure_small_model(harness_workspace)
    _fake_git(monkeypatch, diff=diff)

    with pytest.raises(ConflictError) as exc:
        await _service(CommitProvider(reply)).generate(
            workspace_id=harness_workspace.id,
            repo_path=REPO,
            organization_id=harness_workspace.runner.organization_id,
        )

    assert exc.value.code == code
