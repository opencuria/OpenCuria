"""Native restart repair requires process exclusion beyond an expiring DB lease."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from django.conf import settings

from common.process_ownership import database_lock_path, execution_process_lock_path


def test_live_process_keeps_lock_until_descriptor_closes(execution_guards):
    owner, contender = execution_guards(), execution_guards()
    owner.acquire()
    with pytest.raises(RuntimeError, match="Another live execution process"):
        contender.acquire()
    with pytest.raises(RuntimeError, match="already started"):
        owner.acquire()
    execution_guards.exit(owner)
    contender.acquire()
    execution_guards.exit(contender)
    assert owner.path.exists()  # Reusing the same inode prevents split ownership.


def test_lock_identity_follows_the_database_and_supports_shared_override(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("EXECUTION_PROCESS_LOCK_PATH", raising=False)
    database = settings.DATABASES["default"]
    assert execution_process_lock_path() == database_lock_path(database)
    monkeypatch.setenv("EXECUTION_PROCESS_LOCK_PATH", str(tmp_path / "shared-lock"))
    assert execution_process_lock_path() == tmp_path / "shared-lock"


def test_databases_lock_by_a_digest_of_their_identity_not_their_secrets():
    database = {
        "ENGINE": "common.postgresql",
        "HOST": "db.internal",
        "PORT": "5432",
        "NAME": "opencuria",
        "PASSWORD": "s3cret",
    }

    path = database_lock_path(database)

    assert path.parent == Path(tempfile.gettempdir())
    assert path.name.startswith("opencuria-execution-")
    assert "s3cret" not in str(path)
    assert database_lock_path({**database, "PASSWORD": "other"}) == path
    assert database_lock_path({**database, "HOST": "db2.internal"}) != path
