"""Vocabulary of the plugins app: categories, setting types, setup states.

Plain choices and limits the models, services and schemas share.
"""

from __future__ import annotations

from typing import Final

from django.db import models

#: Sections of the plugin lists (value, label); they say nothing about what is
#: enabled together.
PLUGIN_CATEGORIES: Final = (
    ("development", "Development"),
    ("productivity", "Productivity"),
    ("documents", "Documents"),
    ("design", "Design"),
    ("data", "Data"),
    ("monitoring", "Monitoring"),
    ("security", "Security"),
    ("testing", "Testing"),
    ("communication", "Communication"),
    ("other", "Other"),
)


#: The longest setup script and the bounds of its time limit.
MAX_SETUP_SCRIPT_LENGTH: Final = 64 * 1024
DEFAULT_SETUP_TIMEOUT_SECONDS: Final = 900
MAX_SETUP_TIMEOUT_SECONDS: Final = 3600


class PluginSettingType(models.TextChoices):
    """Value types of plugin settings (never secrets)."""

    TEXT = "text", "Text"
    URL = "url", "URL"
    NUMBER = "number", "Number"
    BOOLEAN = "boolean", "Yes/no"
    SELECT = "select", "Choice"


class PluginSetupStatus(models.TextChoices):
    """Where a plugin's setup stands in one workspace."""

    PENDING = "pending", "Pending"
    RUNNING = "running", "Running"
    READY = "ready", "Ready"
    FAILED = "failed", "Failed"
