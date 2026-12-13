"""Each pinned agent release version is written once in runner/src."""

from __future__ import annotations

from pathlib import Path

from src.runtime import agent_env
from src.runtime.artifacts import codex_artifact, spec

SOURCES = Path(spec.__file__).parents[2]


def _modules_naming(version: str) -> list[str]:
    return sorted(
        str(path.relative_to(SOURCES))
        for path in SOURCES.rglob("*.py")
        if version in path.read_text()
    )


def test_the_claude_version_lives_only_in_the_artifact_spec():
    assert _modules_naming(spec.CLAUDE_VERSION) == ["runtime/artifacts/spec.py"]


def test_the_codex_version_lives_in_its_artifact_and_the_guest_paths_only():
    assert agent_env.CODEX_VERSION == codex_artifact.VERSION
    assert _modules_naming(codex_artifact.VERSION) == [
        "runtime/agent_env.py",
        "runtime/artifacts/codex_artifact.py",
    ]
