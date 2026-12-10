"""Settings fail closed: production unless development is chosen explicitly."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

import config.settings as settings_package
from tests.config.interpreter_fixtures import run_python


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Unset the selector variables; return a private ``.env`` path."""
    for name in ("DJANGO_SETTINGS_MODULE", "DJANGO_ENV"):
        monkeypatch.setenv(name, "recorded")
        monkeypatch.delenv(name)
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings_package, "ENV_FILE", env_file)
    return env_file


def test_settings_default_to_production(clean_env: Path) -> None:
    settings_package.select_settings_module()

    assert os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings.production"


def test_env_file_selects_development(clean_env: Path) -> None:
    clean_env.write_text("DJANGO_ENV=development\n")

    settings_package.select_settings_module()

    assert os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings.development"


def test_unknown_environment_is_rejected(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DJANGO_ENV", "staging")

    with pytest.raises(ImproperlyConfigured, match="DJANGO_ENV"):
        settings_package.select_settings_module()


def test_unconfigured_process_fails_closed() -> None:
    """Without DJANGO_ENV and secrets, startup stops instead of using defaults."""
    result = run_python(
        "from pathlib import Path\n"
        "import config.settings as package\n"
        "package.ENV_FILE = Path('/nonexistent/.env')\n"
        "package.select_settings_module()\n"
        "from django.conf import settings\n"
        "settings.SECRET_KEY\n"
    )

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
