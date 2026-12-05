"""Process identity precedence and workspace/session scoping."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.enums import ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.services.process_lookup import ProcessLookupService
from apps.runners.tests.factories import create_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def records(workspace, runner) -> dict[str, object]:
    """Colliding names and UUID-shaped names in distinct scopes."""
    foreign_workspace = create_workspace(runner=runner, created_by=workspace.created_by)
    sessions = {name: uuid.uuid4() for name in ("own", "other", "absent")}

    def record(name: str, **fields) -> WorkspaceProcess:
        return WorkspaceProcess.objects.create(
            workspace=fields.pop("workspace", workspace),
            name=name,
            command="sleep 60",
            status=ProcessStatus.EXITED,
            **fields,
        )

    persistent = record("worker")
    own_temp = record("worker", kind="temp", session_id=sessions["own"])
    other_temp = record("worker", kind="temp", session_id=sessions["other"])
    foreign = record("foreign", workspace=foreign_workspace)
    return {
        "sessions": sessions,
        "persistent": persistent,
        "own_temp": own_temp,
        "other_temp": other_temp,
        "foreign": foreign,
        "foreign_uuid_name": record(str(foreign.id)),
        "other_session_uuid_name": record(str(other_temp.id)),
        "case_sensitive": record("Worker"),
    }


@pytest.mark.parametrize(
    ("identifier", "kind", "session", "expected"),
    [
        ("persistent_id", None, "own", "persistent"),
        ("persistent_id", "temp", "own", None),
        ("worker", None, None, "persistent"),
        ("worker", None, "own", "own_temp"),
        ("worker", None, "other", "other_temp"),
        ("worker", None, "absent", "persistent"),
        ("worker", "persistent", "own", "persistent"),
        ("worker", "temp", None, None),
        ("worker", "temp", "absent", None),
        ("own_temp_id", None, "other", None),
        ("own_temp_id", "persistent", "own", None),
        # User controls can address a temp by UUID without an agent session.
        ("own_temp_id", None, None, "own_temp"),
        ("other_temp_id", None, "own", "other_session_uuid_name"),
        ("foreign_id", None, None, "foreign_uuid_name"),
        ("foreign", None, None, None),
        ("Worker", None, None, "case_sensitive"),
        ("WORKER", None, None, None),
    ],
)
def test_uuid_wins_then_exact_names_within_the_session_scope(
    records, workspace, identifier, kind, session, expected
):
    """Another workspace's or session's process never resolves by its UUID."""
    value = identifier
    if identifier.endswith("_id"):
        value = str(records[identifier.removesuffix("_id")].id)

    process = ProcessLookupService().resolve(
        workspace.id,
        value,
        kind=kind,
        session_id=records["sessions"][session] if session else None,
    )

    assert getattr(process, "id", None) == (records[expected].id if expected else None)
