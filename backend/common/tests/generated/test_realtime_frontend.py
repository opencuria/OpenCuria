"""The committed /frontend protocol module matches contracts/realtime."""

from __future__ import annotations

from common.generated import realtime_frontend
from common.tests.generated.test_realtime_runner import check_generated


def test_module_matches_the_schema() -> None:
    result = check_generated("backend/common/generated/realtime_frontend.py")
    assert result.returncode == 0, result.stderr


def test_server_and_client_events_are_disjoint() -> None:
    server = {str(event) for event in realtime_frontend.SERVER_EVENTS}
    client = {str(event) for event in realtime_frontend.CLIENT_EVENTS}
    assert not server & client
    assert all(name.startswith("frontend:") for name in client)
