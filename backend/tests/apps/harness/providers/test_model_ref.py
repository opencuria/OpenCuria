"""Namespaced model references: the first slash separates a known provider."""

from __future__ import annotations

import pytest

from apps.harness.providers.model_ref import namespaced_model_id, parse_model_ref


@pytest.mark.parametrize(
    ("ref", "parsed"),
    [
        ("openrouter/openai/gpt-5", ("openrouter", "openai/gpt-5")),
        (" chatgpt/gpt-5-codex ", ("chatgpt", "gpt-5-codex")),
        ("amazon-bedrock/anthropic.claude", ("amazon-bedrock", "anthropic.claude")),
        ("openai-compatible/local", ("openai-compatible", "local")),
        ("anthropic/claude", ("", "")),
        ("openrouter/", ("", "")),
        ("gpt-5", ("", "")),
        ("", ("", "")),
    ],
)
def test_references_split_only_for_known_providers(ref, parsed):
    assert parse_model_ref(ref) == parsed


def test_canonical_ids_drop_whitespace_and_unknown_providers():
    assert namespaced_model_id(" openrouter/openai/gpt-5 ") == "openrouter/openai/gpt-5"
    assert namespaced_model_id("vendor/model") == ""
