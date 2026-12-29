"""Fixtures shared by the runtime artifact tests."""

from __future__ import annotations

import pytest

from tests.runtime.artifacts.claude_fixtures import make_claude_setup
from tests.runtime.artifacts.codex_fixtures import make_codex_setup


@pytest.fixture
def setup_codex(tmp_path, monkeypatch):
    return make_codex_setup(tmp_path, monkeypatch)


@pytest.fixture
def setup_manager(tmp_path, monkeypatch):
    return make_claude_setup(tmp_path, monkeypatch)
