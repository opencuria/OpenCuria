"""The guest broker's frames, clients and streams, without a broker."""

from __future__ import annotations

import json
import os

import pytest

from src.runtime import guest_channels


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": ")])
def test_headers_of_any_json_encoder_are_understood(
    separators: tuple[str, str],
) -> None:
    header = {"op": "ack", "stdout": 12, "stderr": None, "exit": True, "forget": False}

    raw = json.dumps(header, separators=separators).encode()

    assert guest_channels.decode_header(raw) == header


def test_headers_the_broker_writes_are_json() -> None:
    header: guest_channels.Header = {
        "op": "attached",
        "seq": 3,
        "exit": None,
        "closed": True,
        "attached": False,
    }

    assert json.loads(guest_channels.encode_header(header)) == header


@pytest.mark.parametrize(
    "raw", [b"", b"[]", b"{", b'"op"', b'{"seq": 1.5}', b'{"seq": x}', b"\xff{}"]
)
def test_what_is_no_header_is_refused(raw: bytes) -> None:
    with pytest.raises(ValueError, match=r".+"):
        guest_channels.decode_header(raw)


def test_kept_output_goes_only_as_far_as_it_is_confirmed() -> None:
    stream = guest_channels.Stream("stdout", -1, 0)
    stream.feed(b"0123456789")
    assert stream.take() == (0, b"0123456789")

    stream.acknowledge(4)
    stream.acknowledge(2)
    stream.seek(0)

    # Another client gets what nobody confirmed.
    assert stream.take() == (4, b"456789")
    assert (stream.start, stream.end) == (4, 10)
    stream.acknowledge(99)
    assert (stream.start, stream.end) == (10, 10)


def test_a_ring_keeps_its_newest_output_whoever_confirmed_it() -> None:
    stream = guest_channels.Stream("stdout", -1, 4)
    stream.feed(b"0123456789")
    stream.acknowledge(10)

    assert stream.take() == (6, b"6789")
    stream.seek(None)
    assert stream.take() == (6, b"6789")


def test_frames_arrive_in_any_pieces() -> None:
    reader, writer = os.pipe()
    client = guest_channels.Client(writer, now=0)
    sent = guest_channels.encode_frame({"op": "write", "seq": 1}, b"payload") * 2
    frames: list[tuple[bytes, bytes]] = []
    try:
        for byte in sent:
            client.inbox.append(byte)
            if (frame := client.frame()) is not None:
                frames.append(frame)
    finally:
        os.close(reader)
        os.close(writer)

    assert frames == [(b'{"op": "write", "seq": 1}', b"payload")] * 2
    assert not client.inbox


def test_a_client_stalls_once_it_took_nothing_for_a_while() -> None:
    reader, writer = os.pipe()
    client = guest_channels.Client(writer, now=0)
    try:
        assert not client.stalled(guest_channels.STALLED)  # Nothing waits for it.
        client.outbox += bytes(1024 * 1024)
        assert client.flush(now=1)
        assert client.stalls_at == 1 + guest_channels.STALLED
        assert client.flush(now=5)
        assert not client.stalled(guest_channels.STALLED)
        assert client.stalled(1 + guest_channels.STALLED)
        os.read(reader, 64 * 1024)
        assert client.flush(now=30)
        assert not client.stalled(30)
    finally:
        os.close(reader)
        os.close(writer)
