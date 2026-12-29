"""Compare the message contracts with those of an older release.

During an update both releases talk to each other: a new backend to the runners and
open tabs of before, a new runner to the brokers it finds, a new worker to the runs the
old one hands over. Every side must accept what the other may send, and no message may
disappear. New messages are fine: nobody sends them to a side that does not announce them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from contracts.accepts import Comparison, Schema, Side, as_schema

#: Per direction the messages, and per message its parts. The payload travels in the
#: direction, every other part back.
Catalogue = dict[str, dict[str, Schema]]
_PAYLOAD = "payload"
_ENDPOINTS = "x-endpoints"
#: Numbers and names both sides rely on.
_CONSTANTS = ("x-constants", "x-error-status", "x-retry-after")


@dataclass(frozen=True)
class Contract:
    """A contract file, and who talks to whom while an update runs."""

    path: str
    #: Directions in which the older release sends and the newer one receives.
    older_sends: frozenset[str]
    newer_sends: frozenset[str]
    #: What stays the same across major versions as well: a direction, or a message.
    forever: tuple[str, ...] = ()


def _both(path: str, *directions: str, forever: tuple[str, ...] = ()) -> Contract:
    return Contract(path, frozenset(directions), frozenset(directions), forever)


CONTRACTS = (
    # Runners follow the backend: they are as old as it or older.
    Contract(
        "contracts/realtime/runner.schema.json",
        older_sends=frozenset({"runner_to_backend", "runner_to_backend_calls"}),
        newer_sends=frozenset({"backend_to_runner", "backend_to_runner_calls"}),
        # By these a runner of any age is there and gets the version that fits.
        forever=(
            "runner_to_backend runner:register",
            "runner_to_backend runner:heartbeat",
            "runner_to_backend runner:update_status",
            "backend_to_runner_calls runner:update",
        ),
    ),
    # Open tabs are older than the server, apps of the store may be newer.
    _both("contracts/realtime/frontend.schema.json", "server_events", "client_events"),
    # A broker lives as long as its process, with the runner that started it or later ones.
    Contract(
        "contracts/broker/broker.schema.json",
        older_sends=frozenset({"broker_to_runner"}),
        newer_sends=frozenset({"runner_to_broker"}),
    ),
    # A rollback hands the runs back to the older worker.
    _both("contracts/handover/run.schema.json", "worker_to_worker"),
    # The proxy is updated on its own and serves every major version.
    _both("contracts/push/proxy.schema.json", _ENDPOINTS, forever=("",)),
)


def concerns(finding: str, part: str) -> bool:
    """Whether a line of :func:`differences` tells about *part* of a contract.

    A part is how such lines begin: a direction, a message or a field of one.
    """
    return not part or f"{finding} ".startswith((f"{part} ", f"{part}:", f"{part}."))


def catalogue(document: Schema) -> Catalogue:
    """Return the messages of a contract by direction."""
    if _ENDPOINTS in document:
        endpoints = as_schema(document[_ENDPOINTS])
        return {
            _ENDPOINTS: {
                name: _endpoint(as_schema(schema)) for name, schema in endpoints.items()
            }
        }
    found: Catalogue = {}
    for direction, node in as_schema(document["properties"]).items():
        messages = as_schema(as_schema(node)["properties"])
        found[direction] = {
            name: as_schema(as_schema(schema)["properties"])
            if direction.endswith("_calls")
            else {_PAYLOAD: schema}
            for name, schema in messages.items()
        }
    return found


def _endpoint(endpoint: Schema) -> Schema:
    """Return the body and the answers of a REST call as parts of a message."""
    answers = as_schema(endpoint["responses"])
    return {_PAYLOAD: endpoint["request"], "errors": endpoint["errors"], **answers}


def differences(contract: Contract, older: Side, newer: Side) -> list[str]:
    """Return a line for everything that breaks a connection between both sides."""
    before, after = catalogue(older.document), catalogue(newer.document)
    found: list[str] = []
    for direction, messages in before.items():
        for name, parts in messages.items():
            now = after.get(direction, {}).get(name)
            if now is None:
                found.append(f"{direction} {name}: {newer.name} does not know it")
                continue
            for part, schema in parts.items():
                where = f"{direction} {name} {part}"
                if part not in now:
                    found.append(f"{where}: {newer.name} does not know it")
                    continue
                for comparison in _comparisons(contract, direction, part, older, newer):
                    mine, other = now[part], schema
                    if comparison.receiver is older:
                        mine, other = other, mine
                    found += comparison.differences(mine, other, where)
    return found + list(_changed_constants(older, newer))


def _comparisons(
    contract: Contract, direction: str, part: str, older: Side, newer: Side
) -> Iterator[Comparison]:
    """Yield who receives this part from whom."""
    senders = [
        sender
        for sender, sends in (
            (older, contract.older_sends),
            (newer, contract.newer_sends),
        )
        if direction in sends
    ]
    for sender in senders:
        other = newer if sender is older else older
        if part == _PAYLOAD:
            yield Comparison(receiver=other, sender=sender)
        else:
            yield Comparison(receiver=sender, sender=other)


def _changed_constants(older: Side, newer: Side) -> Iterator[str]:
    """Yield the shared numbers and names that are gone or differ."""
    before, after = _constants(older.document), _constants(newer.document)
    for name, value in before.items():
        if name not in after:
            yield f"{name}: {newer.name} does not have it"
        elif after[name] != value:
            yield f"{name}: {after[name]} instead of {value}"


def _constants(document: Schema) -> dict[str, str]:
    """Return the constants; every entry of a table is one of its own."""
    found: dict[str, str] = {}
    for keyword in _CONSTANTS:
        table = document.get(keyword)
        entries: Schema = {"": table}
        if isinstance(table, dict):
            entries = cast("Schema", table)
        for name, entry in entries.items():
            value = entry
            if isinstance(entry, dict) and "value" in entry:
                value = cast("Schema", entry)["value"]
            path = f"{keyword} {name}".strip()
            if isinstance(value, dict):
                for key, inner in cast("Schema", value).items():
                    found[f"{path} {key}"] = json.dumps(inner, sort_keys=True)
            elif value is not None:
                found[path] = json.dumps(value, sort_keys=True)
    return found
