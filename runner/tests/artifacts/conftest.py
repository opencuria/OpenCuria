"""Fixtures shared by the runtime artifact tests."""

from __future__ import annotations

import pytest

from tests.artifacts.codex_support import make_codex_setup


@pytest.fixture
def setup_codex(tmp_path, monkeypatch):
    return make_codex_setup(tmp_path, monkeypatch)
