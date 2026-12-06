"""Tests for Claude model catalog validation and engine state storage."""

from __future__ import annotations

import pytest

from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
    ENGINE_IDS,
    claude_model_effort,
    list_claude_models,
    normalize_claude_effort,
    normalize_claude_model,
    resolve_claude_sdk_model,
)
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository


def test_claude_catalog_is_separate_and_constrained() -> None:
    models = list_claude_models()
    assert ENGINE_IDS == ("native", "claude", "codex")
    assert {model.id for model in models} == {"sonnet", "opus", "fable", "haiku"}
    assert all(model.provider == "claude" for model in models)
    assert all(model.supports_tools for model in models)
    assert all(model.context_length == 1_000_000 for model in models)
    assert all(model.max_output_tokens == 128_000 for model in models)
    assert CLAUDE_AGENT_SDK_VERSION == "0.2.180"
    assert CLAUDE_CODE_CLI_VERSION == "2.1.321"
    assert normalize_claude_model(" Opus ") == "opus"
    assert normalize_claude_model(" Fable ") == "fable"
    assert resolve_claude_sdk_model("sonnet") == "sonnet"
    assert resolve_claude_sdk_model("fable") == "fable"
    assert resolve_claude_sdk_model("claude-fable-5-2") == "claude-fable-5-2"
    assert resolve_claude_sdk_model("claude-haiku-5-5") == "claude-haiku-5-5"
    assert resolve_claude_sdk_model("claude-opus-4-6-20250514") == (
        "claude-opus-4-6-20250514"
    )
    assert normalize_claude_effort(" HIGH ") == "high"
    assert normalize_claude_effort("Ultracode") == "ultracode"
    assert claude_model_effort("ultracode") == "xhigh"
    assert claude_model_effort("max") == "max"
    assert all(
        model.reasoning_efforts
        == ("low", "medium", "high", "xhigh", "max", "ultracode")
        for model in models
    )
    for bad in ("", "openrouter/anthropic/claude", "some-random-model"):
        with pytest.raises(ValueError, match=r"Claude model must not be empty|Invalid"):
            normalize_claude_model(bad)
    for bad in ("", "ultra"):
        with pytest.raises(ValueError, match="Invalid Claude reasoning effort"):
            normalize_claude_effort(bad)


def test_repo_validates_external_session_id_and_subpath(harness_workspace) -> None:
    session = HarnessSession.objects.create(
        workspace=harness_workspace,
        organization_id=harness_workspace.runner.organization_id,
    )
    with pytest.raises(ValueError, match="external_session_id"):
        HarnessEngineRepository.append_transcript_entries(
            session.id,
            external_session_id="",
            subpath="",
            entries=[{"type": "message"}],
        )
    with pytest.raises(ValueError, match="subpath"):
        HarnessEngineRepository.append_transcript_entries(
            session.id,
            external_session_id="external",
            subpath="x" * 256,
            entries=[{"type": "message"}],
        )
