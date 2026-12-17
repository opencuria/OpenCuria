"""Plugin icons are stored once per content hash."""

from __future__ import annotations

import pytest

from apps.plugins.models import PluginIcon
from apps.plugins.repositories.icons import PluginIconRepository

pytestmark = pytest.mark.django_db


def test_the_first_store_wins_and_lookups_go_by_hash():
    first = PluginIconRepository.store(
        sha256="d" * 64, content_type="image/png", data=b"one"
    )
    again = PluginIconRepository.store(
        sha256="d" * 64, content_type="image/svg+xml", data=b"two"
    )

    assert again.id == first.id
    stored = PluginIconRepository.get("d" * 64)
    assert stored is not None
    assert (stored.content_type, bytes(stored.data)) == ("image/png", b"one")
    assert PluginIcon.objects.filter(sha256="d" * 64).count() == 1
    assert PluginIconRepository.get("e" * 64) is None
