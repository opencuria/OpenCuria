"""The previews app refuses to start with a malformed configuration."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured

from apps.previews.apps import PreviewsConfig


def test_malformed_preview_settings_stop_the_start(settings):
    config = apps.get_app_config("previews")
    assert isinstance(config, PreviewsConfig)
    settings.PUBLIC_URL = "https://oc.test"
    settings.PREVIEW_DOMAIN = "preview.oc.test"
    settings.PREVIEW_PORTS = "8100-8199"
    with pytest.raises(ImproperlyConfigured, match="not both"):
        config.ready()
    settings.PREVIEW_PORTS = ""
    config.ready()
