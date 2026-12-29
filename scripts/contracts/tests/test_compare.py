"""Tests for the comparison of message contracts, with changes to the real ones."""

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from contracts import rest
from contracts.accepts import Side
from contracts.compare import CONTRACTS, catalogue, differences
from repo_rules.repository import REPO_ROOT

#: A contract, and a change to one.
Document = dict[str, Any]
Edit = Callable[[Document], object]

BY_PATH = {contract.path: contract for contract in CONTRACTS}
RUNNER = "contracts/realtime/runner.schema.json"
FRONTEND = "contracts/realtime/frontend.schema.json"
BROKER = "contracts/broker/broker.schema.json"
HANDOVER = "contracts/handover/run.schema.json"
PROXY = "contracts/push/proxy.schema.json"


def load(path: str) -> Document:
    return json.loads((REPO_ROOT / path).read_text(encoding="utf-8"))


def changed(path: str, *edits: Edit):
    """Compare the contract as it is with the one *edits* make of it."""
    before = load(path)
    after = copy.deepcopy(before)
    for edit in edits:
        edit(after)
    return differences(BY_PATH[path], Side("1.4", before), Side("1.5", after))


def add_key(definition: str, key: str, *, required: bool = False) -> Edit:
    """Return an edit that gives a definition another key."""

    def edit(document: Document):
        node = document["$defs"][definition]
        node.setdefault("properties", {})[key] = {"type": "string"}
        if required:
            node.setdefault("required", []).append(key)

    return edit


def drop_key(definition: str, key: str) -> Edit:
    """Return an edit that takes a key from a definition."""

    def edit(document: Document):
        node = document["$defs"][definition]
        del node["properties"][key]
        if key in node["required"]:
            node["required"].remove(key)

    return edit


def test_every_contract_is_compared():
    files = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "contracts").rglob("*.json")
        if "examples" not in path.parts
    }

    assert files == {rest.PATH, *BY_PATH}


@pytest.mark.parametrize("path", BY_PATH)
def test_every_direction_has_a_sender(path: str):
    contract = BY_PATH[path]
    found = catalogue(load(path))

    assert set(found) == contract.older_sends | contract.newer_sends
    assert all(found.values()), "a direction without messages"


@pytest.mark.parametrize("path", BY_PATH)
def test_a_contract_agrees_with_itself(path: str):
    assert changed(path) == []


@pytest.mark.parametrize("path", [RUNNER, FRONTEND, BROKER, HANDOVER])
def test_optional_keys_and_new_messages_break_nothing(path: str):
    def announce(document: Document):
        definitions = document["$defs"]
        for name, node in definitions.items():
            if (
                node.get("type") == "object"
                and node.get("additionalProperties") is None
            ):
                add_key(name, "brand_new")(document)
        definitions["Fresh"] = {"type": "object"}
        for direction in document["properties"].values():
            parts = {"payload": {"$ref": "#/$defs/Fresh"}, "ack": {"type": "object"}}
            call = {"type": "object", "properties": parts}
            is_call = "Calls" in direction["title"]
            direction["properties"]["fresh:message"] = call if is_call else parts["ack"]
        document["x-constants"]["FRESH"] = {"value": 1}

    assert changed(path, announce) == []


def test_a_runner_of_before_must_be_understood():
    """It sends without the key, so the backend must not insist on it."""
    found = changed(RUNNER, add_key("RunnerHeartbeat", "mood", required=True))

    message = "runner_to_backend runner:heartbeat payload"
    assert found == [f"{message}: 1.5 requires mood, which 1.4 may leave out"]


def test_the_backend_may_promise_more_to_a_runner_of_before():
    document = load(RUNNER)
    commands = document["properties"]["backend_to_runner"]["properties"]
    name = commands["terminal:resize"]["$ref"].removeprefix("#/$defs/")

    assert changed(RUNNER, add_key(name, "mood", required=True)) == []
    key = document["$defs"][name]["required"][0]
    found = changed(RUNNER, drop_key(name, key))
    assert f"1.4 requires {key}, which 1.5 may leave out" in found[0]


def test_the_answer_of_a_call_goes_the_other_way():
    """The runner of before sends the call, so it reads the new backend's answer."""
    found = changed(RUNNER, drop_key("StreamOutputAck", "ok"))

    assert "ack: 1.4 requires ok, which 1.5 may leave out" in found[0]


def test_tabs_are_older_and_apps_may_be_newer():
    status = "WorkspaceStatusChanged"

    lost = changed(FRONTEND, drop_key(status, "workspace_id"))
    demanded = changed(FRONTEND, add_key(status, "mood", required=True))

    assert "1.4 requires workspace_id, which 1.5 may leave out" in lost[0]
    assert "1.5 requires mood, which 1.4 may leave out" in demanded[0]


def test_a_new_value_reaches_a_receiver_that_does_not_know_it():
    def edit(document: Document):
        document["$defs"]["Error"]["properties"]["code"]["enum"].append("tired")

    def shrink(document: Document):
        document["$defs"]["Error"]["properties"]["code"]["enum"].remove("gap")

    # Brokers are never newer than their runner: only what the old ones send counts.
    assert changed(BROKER, edit) == []
    assert changed(BROKER, shrink) == [
        'broker_to_runner error payload.code: 1.5 refuses the value "gap" of 1.4'
    ]


def test_a_message_must_not_disappear():
    def edit(document: Document):
        del document["properties"]["broker_to_runner"]["properties"]["written"]
        del document["properties"]["runner_to_broker"]

    found = changed(BROKER, edit)

    assert "broker_to_runner written: 1.5 does not know it" in found
    assert "runner_to_broker attach: 1.5 does not know it" in found


def test_the_part_of_a_call_must_not_disappear():
    def edit(document: Document):
        calls = document["properties"]["runner_to_backend_calls"]["properties"]
        del calls["workspace:stream_output"]["properties"]["ack"]

    assert changed(RUNNER, edit) == [
        "runner_to_backend_calls workspace:stream_output ack: 1.5 does not know it"
    ]


def test_a_rollback_hands_runs_to_the_older_worker():
    def edit(document: Document):
        document["$defs"]["HandedOverRun"]["properties"]["v"]["enum"] = [2]

    found = changed(HANDOVER, edit)

    assert found == [
        "worker_to_worker run payload.v: 1.5 refuses the value 1 of 1.4",
        "worker_to_worker run payload.v: 1.4 refuses the value 2 of 1.5",
    ]


def test_the_proxy_is_updated_on_its_own():
    """It refuses unknown keys: a new one breaks every proxy of before."""

    def edit(document: Document):
        document["$defs"]["PushOut"]["properties"]["status"]["const"] = "queued"

    found = changed(PROXY, add_key("PushIn", "mood"), edit)

    assert "x-endpoints POST /v1/push payload: 1.4 refuses the key mood of 1.5" in found
    answer = "x-endpoints POST /v1/push 200.status"
    assert f'{answer}: 1.4 refuses the value "queued" of 1.5' in found


@pytest.mark.parametrize(
    ("path", "table", "name", "value", "finding"),
    [
        (RUNNER, "x-constants", "FILE_CHUNK_B64_SIZE", {"value": 8}, "8 instead of"),
        (RUNNER, "x-constants", "FILE_CHUNK_B64_SIZE", None, "1.5 does not have it"),
        (PROXY, "x-constants", "PAYLOAD_BUDGET", {"alert": 1}, "alert: 1 instead of"),
        (PROXY, "x-error-status", "unregistered", 404, "unregistered: 404 instead of"),
    ],
)
def test_shared_numbers_stay(
    path: str, table: str, name: str, value: object, finding: str
):
    def edit(document: Document):
        del document[table][name]
        if value is not None:
            document[table][name] = value

    assert any(finding in line for line in changed(path, edit))


def test_a_table_may_grow_but_not_lose_an_entry():
    table = "GIT_OPERATION_ARGS"

    def grow(document: Document):
        document["x-constants"][table]["value"]["brand_new"] = []

    def shrink(document: Document):
        document["x-constants"][table]["value"].pop("list_repos")

    assert changed(RUNNER, grow) == []
    assert changed(RUNNER, shrink) == [
        f"x-constants {table} list_repos: 1.5 does not have it"
    ]


def test_every_header_that_was_promised_stays():
    found = changed(PROXY, lambda document: document["x-retry-after"].pop())

    before = '["provider_unavailable", "rate_limited"]'
    assert found == [f'x-retry-after: ["provider_unavailable"] instead of {before}']
