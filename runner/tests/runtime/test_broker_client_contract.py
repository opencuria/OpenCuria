"""Runner and broker send exactly the frames of ``contracts/broker/broker.schema.json``.

A runner drives brokers that older releases started, so CI compares that contract with
the last release. It has to be what the two programs really send.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import jsonschema
import pytest

from src.runtime.broker_client import WRITE_SIZE, BrokerClient, encode_frame
from src.runtime.managed_process import TerminalSize
from tests.support.guest import LocalConnection, LocalGuest, RawClient, connect_broker

_FILE = Path(__file__).parents[3] / "contracts" / "broker" / "broker.schema.json"
CONTRACT = json.loads(_FILE.read_text(encoding="utf-8"))


def _operations(direction: str) -> dict[str, dict[str, object]]:
    """Return the schema of every operation a side may send."""
    messages = CONTRACT["properties"][direction]["properties"]
    names = {name: node["$ref"].split("/")[-1] for name, node in messages.items()}
    return {name: CONTRACT["$defs"][definition] for name, definition in names.items()}


def _checked(direction: str, header: dict[str, object]) -> str:
    """Check a header against the contract and return its operation."""
    operation = str(header.pop("op"))
    schema = _operations(direction)[operation]
    jsonschema.Draft202012Validator(schema).validate(header)
    declared = schema.get("properties", {})
    assert isinstance(declared, dict)
    assert header.keys() <= declared.keys(), f"{operation} has undeclared keys"
    return operation


def _headers(stream: bytes) -> Iterator[dict[str, object]]:
    """Yield the headers of the complete frames of a connection."""
    while len(stream) >= 8:
        header, payload = (int.from_bytes(stream[at : at + 4], "big") for at in (0, 4))
        if len(stream) < 8 + header + payload:
            return
        yield json.loads(stream[8 : 8 + header])
        stream = stream[8 + header + payload :]


class Recorded:
    """Connections of the runner's client that keep everything sent and received."""

    def __init__(self, control: Path) -> None:
        self._control = control
        self._connection: LocalConnection | None = None
        self.sent = b""
        self.received = b""

    async def connect(self) -> Recorded:
        """Connect as ``BrokerClient`` expects it."""
        self._connection = await connect_broker(str(self._control))
        return self

    def write(self, data: bytes) -> None:
        """Send bytes."""
        assert self._connection is not None
        self.sent += data
        self._connection.write(data)

    async def read(self) -> bytes:
        """Return received bytes."""
        assert self._connection is not None
        data = await self._connection.read()
        self.received += data
        return data

    def close(self) -> None:
        """Close the connection."""
        assert self._connection is not None
        self._connection.close()

    def operations(self) -> tuple[set[str], set[str]]:
        """Check every frame; return what the runner and the broker sent."""
        sent = {_checked("runner_to_broker", each) for each in _headers(self.sent)}
        answers = _headers(self.received)
        return sent, {_checked("broker_to_runner", each) for each in answers}


async def _use_a_process(guest: LocalGuest) -> Recorded:
    """Write, read, ask and confirm the end."""
    control = guest.start(["sh", "-c", "cat; echo done >&2; exit 3"], name="pipes")
    connection = Recorded(control)
    client = BrokerClient(connection.connect)
    await client.attach()
    await client.write(b"some input")
    await client.status()
    output = await client.output("stdout", 100)
    client.acknowledge("stdout", len(output.data))
    await client.write_eof()
    assert await asyncio.wait_for(client.wait(), 15) == 3
    await client.release(forget=True)
    return connection


async def _use_a_terminal(guest: LocalGuest) -> Recorded:
    """Resize a terminal and end its process."""
    control = guest.start(["sleep", "60"], kind="terminal", size=TerminalSize(80, 24))
    connection = Recorded(control)
    client = BrokerClient(connection.connect, terminal=True)
    await client.attach()
    client.resize(132, 50)
    await client.terminate(forget=True)
    return connection


async def test_every_frame_is_declared_and_every_declared_frame_is_sent(
    guest: LocalGuest,
) -> None:
    connections = [await _use_a_process(guest), await _use_a_terminal(guest)]

    sent, answered = (
        set().union(*sides)
        for sides in zip(*(each.operations() for each in connections), strict=True)
    )
    assert sent == set(_operations("runner_to_broker"))
    # Errors have a test of their own: a runner causes none.
    assert answered == set(_operations("broker_to_runner")) - {"error"}


def _refusal(client: RawClient) -> dict[str, object]:
    """Check the next error against the contract and return it."""
    header = client.receive_until("error")[-1].header
    assert _checked("broker_to_runner", dict(header)) == "error"
    return header


def test_every_declared_refusal_is_one_the_broker_gives(guest: LocalGuest) -> None:
    control = guest.start(["sleep", "60"])
    with RawClient(control) as first, RawClient(control) as second:
        first.send("juggle")
        refusals = [_refusal(first)]
        first.send("write", b"x", seq=1)
        refusals.append(_refusal(first))
        first.attach()
        first.send("write", b"x", seq=7)
        refusals.append(_refusal(first))
        first.send("resize", cols=80, rows=24)
        refusals.append(_refusal(first))
        for sequence in range(1, 6):
            first.send("write", bytes(WRITE_SIZE), seq=sequence)
        refusals.append(_refusal(first))
        second.attach()
        refusals.append(_refusal(first))
        second.socket.sendall(encode_frame({"op": "status"}).replace(b"{", b"<"))
        refusals.append(_refusal(second))

    schema = _operations("broker_to_runner")["error"]
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert [each["code"] for each in refusals] == [
        *("operation", "detached", "gap", "resize", "full", "replaced", "frame")
    ]
    assert {each["code"] for each in refusals} == set(properties["code"]["enum"])
    assert refusals[2]["seq"] == 7


@pytest.mark.parametrize("side", ["broker_client", "guest_broker"])
def test_both_sides_speak_the_version_of_the_contract(side: str) -> None:
    source = Path(__file__).parents[2] / "src" / "runtime" / f"{side}.py"
    version = CONTRACT["x-constants"]["VERSION"]["value"]

    assert f"\nVERSION = {version}\n" in source.read_text(encoding="utf-8")
