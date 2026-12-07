"""Service results checked against the realtime contract before they leave."""

from __future__ import annotations

import pytest

from src import realtime
from src.generated import realtime_runner as protocol
from src.realtime import PayloadContractError, conform, json_object

STOPPED = {"workspace_id": "w", "generation": 3, "epoch": "e"}


def test_json_object_keeps_objects_and_answers_none_otherwise():
    payload = {"workspace_id": "w"}

    assert json_object(payload) is payload
    for value in (None, "w", ["w"], 3):
        assert json_object(value) is None


def test_a_conforming_payload_is_returned_with_undeclared_keys_dropped():
    payload = conform(
        protocol.DESKTOP_STOPPED, {**STOPPED, "ok": True, "guest_secret": "x"}
    )

    assert payload == {**STOPPED, "ok": True}


@pytest.mark.parametrize(
    ("data", "fields"),
    [
        ({"workspace_id": "w", "epoch": "e"}, "generation"),
        ({**STOPPED, "generation": "3"}, "generation"),
        ({**STOPPED, "generation": 3.0}, "generation"),
        ({**STOPPED, "ok": 1, "epoch": None}, "epoch, ok"),
    ],
)
def test_nonconforming_payloads_are_refused_without_coercion(data, fields):
    with pytest.raises(PayloadContractError) as refused:
        conform(protocol.DESKTOP_STOPPED, data)

    assert str(refused.value) == (
        "desktop:stopped payload does not conform to the realtime contract: " + fields
    )


def test_a_payload_that_is_no_object_is_refused():
    with pytest.raises(PayloadContractError, match="desktop:stopped payload"):
        conform(protocol.DESKTOP_STOPPED, ["w", 3, "e"])


def test_the_adapter_of_an_event_is_built_once(monkeypatch):
    monkeypatch.setattr(realtime, "_adapters", {})

    conform(protocol.DESKTOP_STOPPED, STOPPED)
    adapter = realtime._adapters[protocol.DESKTOP_STOPPED]
    conform(protocol.DESKTOP_STOPPED, STOPPED)

    assert realtime._adapters == {protocol.DESKTOP_STOPPED: adapter}
