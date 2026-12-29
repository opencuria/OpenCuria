"""Every OAuth server test runs on a known public origin with fresh throttles."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.core.cache import cache

#: The installation's public origin in these tests.
PUBLIC_URL = "https://opencuria.example.com"


@pytest.fixture(autouse=True)
def public_origin(settings) -> Iterator[None]:
    """Serve the OAuth server on :data:`PUBLIC_URL` with empty rate limits."""
    settings.PUBLIC_URL = PUBLIC_URL
    cache.clear()
    yield
    cache.clear()
