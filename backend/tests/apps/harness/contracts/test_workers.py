"""How the workers name themselves to the database."""

from __future__ import annotations

import uuid

from apps.harness.contracts.workers import database_client_name


def test_every_worker_has_a_name_of_its_own_that_is_not_cut_off() -> None:
    """PostgreSQL keeps 63 characters; the rest would not be found again."""
    names = {database_client_name(uuid.uuid4()) for _ in range(3)}
    assert len(names) == 3
    assert max(map(len, names)) <= 63
