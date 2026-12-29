"""Tests for the WebSocket client."""

import threading

import pytest

from live_update.websocket import ClosedError, WebSocket, authority


@pytest.fixture
def pair(sockets):
    """Return a client and the server's end of its connection."""
    peers = []

    def accept():
        peers.append(sockets.next())
        peers[0].accept()

    thread = threading.Thread(target=accept)
    thread.start()
    client = WebSocket("127.0.0.1", sockets.port, "/ws/?EIO=4")
    thread.join()
    yield client, peers[0]
    client.close()


def test_messages_of_every_size_arrive_in_both_directions(pair):
    client, peer = pair

    assert peer.request == "GET /ws/?EIO=4 HTTP/1.1\r\n"
    for text in ("", "ä" * 60, "b" * 300, "c" * 70_000):
        client.send(text)
        assert peer.receive() == (1, text)
        peer.send(text)
        assert client.receive(10) == text


def test_a_message_in_pieces_with_a_ping_between_them_is_whole(pair):
    client, peer = pair
    peer.send("one ", last=False)
    peer.send("alive?", kind=0x9)
    peer.send("message", kind=0x0)

    assert client.receive(10) == "one message"
    assert peer.receive() == (0xA, "alive?")


def test_the_end_of_the_connection_is_told(pair):
    client, peer = pair
    peer.send("\x03\x00restart", kind=0x8)

    with pytest.raises(ClosedError, match="The server closed: restart"):
        client.receive(10)
    peer.close()
    with pytest.raises(OSError, match=r"[Cc]onnection"):
        client.receive(10)


def test_silence_is_no_end(pair):
    client, peer = pair

    with pytest.raises(TimeoutError):
        client.receive(0.05)
    peer.send("later")
    assert client.receive(10) == "later"


def test_a_gateway_without_a_server_is_no_connection(sockets):
    thread = threading.Thread(target=lambda: sockets.next().refuse())
    thread.start()

    with pytest.raises(ClosedError, match=r"No WebSocket: HTTP/1\.1 502"):
        WebSocket("127.0.0.1", sockets.port, "/ws/")
    thread.join()


def test_the_origin_is_written_as_a_browser_does():
    assert authority("192.0.2.1", 80) == "192.0.2.1"
    assert authority("192.0.2.1", 8080) == "192.0.2.1:8080"
