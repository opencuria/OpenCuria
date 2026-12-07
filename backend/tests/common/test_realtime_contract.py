"""Tests for validating untrusted realtime payloads against the contract."""

from __future__ import annotations

from structlog.testing import capture_logs

from common.generated.realtime_frontend import FRONTEND_SUBSCRIBE_WORKSPACE
from common.generated.realtime_runner import (
    DESKTOP_CLIPBOARD_READ,
    OPERATION_HEARTBEAT,
    TERMINAL_OUTPUT,
)
from common.realtime_contract import parse_ack, parse_payload


def test_a_conforming_runner_payload_is_returned() -> None:
    """A payload matching its event's type comes back unchanged."""
    data = {"workspace_id": "ws-1", "terminal_id": "t-1", "data": "aGk="}

    assert parse_payload(TERMINAL_OUTPUT, data) == data


def test_undeclared_keys_are_removed_from_a_closed_payload() -> None:
    """Keys the contract does not declare never reach the handler."""
    data = {
        "workspace_id": "ws-1",
        "terminal_id": "t-1",
        "data": "aGk=",
        "injected": "value",
    }

    assert parse_payload(TERMINAL_OUTPUT, data) == {
        "workspace_id": "ws-1",
        "terminal_id": "t-1",
        "data": "aGk=",
    }


def test_open_payloads_keep_their_extra_json_items() -> None:
    """Types that allow extra items keep them."""
    data = {
        "operation_id": "op-1",
        "attempt": 2,
        "target": "workspace",
        "runner_id": "r-1",
        "phase": "copying",
    }

    assert parse_payload(OPERATION_HEARTBEAT, data) == data


def test_values_are_not_coerced() -> None:
    """Strict mode refuses a numeric string where the contract wants an integer."""
    data = {
        "operation_id": "op-1",
        "attempt": "2",
        "target": "workspace",
        "runner_id": "r-1",
    }

    with capture_logs() as logs:
        assert parse_payload(OPERATION_HEARTBEAT, data) is None

    assert logs[0]["event"] == "realtime_payload_rejected"


def test_a_rejected_payload_is_logged_without_its_input() -> None:
    """The log names the event and the error locations, never the values."""
    data = {"workspace_id": "ws-1", "terminal_id": "t-1", "data": 7, "x": "secret"}

    with capture_logs() as logs:
        assert parse_payload(TERMINAL_OUTPUT, data) is None

    assert len(logs) == 1
    entry = logs[0]
    assert entry["event"] == "realtime_payload_rejected"
    assert entry["event_name"] == "terminal:output"
    assert entry["payload"] == "payload"
    assert entry["log_level"] == "warning"
    assert [error["loc"] for error in entry["errors"]] == [("data",)]
    assert "secret" not in repr(entry)
    assert all("input" not in error for error in entry["errors"])


def test_non_mapping_payloads_are_rejected() -> None:
    """A list or a string is never a payload object."""
    with capture_logs():
        assert parse_payload(TERMINAL_OUTPUT, ["ws-1"]) is None
        assert parse_payload(TERMINAL_OUTPUT, "ws-1") is None


def test_client_events_validate_their_payload() -> None:
    """Frontend events use the same strict validation."""
    assert parse_payload(FRONTEND_SUBSCRIBE_WORKSPACE, {"workspace_id": "ws-1"}) == {
        "workspace_id": "ws-1"
    }
    with capture_logs() as logs:
        assert parse_payload(FRONTEND_SUBSCRIBE_WORKSPACE, {}) is None

    assert logs[0]["event_name"] == "frontend:subscribe_workspace"


def test_acknowledgements_are_validated_against_the_ack_type() -> None:
    """A runner's answer to a call conforms to the call's ack type or is dropped."""
    assert parse_ack(DESKTOP_CLIPBOARD_READ, {"ok": True, "text": "copied"}) == {
        "ok": True,
        "text": "copied",
    }
    with capture_logs() as logs:
        assert parse_ack(DESKTOP_CLIPBOARD_READ, {"ok": "yes"}) is None

    assert logs[0]["event_name"] == "desktop:clipboard_read"
    assert logs[0]["payload"] == "ack"
