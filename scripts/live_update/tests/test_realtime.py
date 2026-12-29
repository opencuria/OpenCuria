"""Tests for the realtime connection of an app."""

import json
import queue
import threading

import pytest

from live_update.api import Api
from live_update.realtime import Realtime
from live_update.tools import wait_for

OPENING = '0{"sid":"s","pingInterval":25000,"pingTimeout":20000}'


class Server:
    """The other end: accepts apps as Socket.IO does."""

    def __init__(self, sockets):
        self._sockets = sockets
        self.token = ""

    def join(self, answer='40/frontend,{"sid":"n"}'):
        peer = self._sockets.next()
        peer.accept()
        peer.send(OPENING)
        _, hello = peer.receive()
        assert hello.startswith("40/frontend,")
        self.token = json.loads(hello.partition(",")[2])["token"]
        peer.send(answer)
        return peer


@pytest.fixture
def app(sockets, api, clock):
    """Return an open connection, the server's end, and what the app was told."""
    told = queue.Queue()
    there = Api("127.0.0.1", sockets.port, api.account)
    app = Realtime(
        there, lambda *event: told.put(event), lambda: told.put(("connected", {}))
    )
    server, peers = Server(sockets), []
    thread = threading.Thread(target=lambda: peers.append(server.join()))
    thread.start()
    app.open()
    thread.join()
    assert told.get(timeout=10) == ("connected", {})
    yield app, server, peers[0], told
    app.close()


def event(name, data):
    return f"42/frontend,{json.dumps([name, data])}"


def test_it_signs_in_hands_on_events_and_sends_some(app):
    connection, server, peer, told = app
    assert server.token == "token"

    peer.send("2")
    assert peer.receive() == (1, "3")
    peer.send(event("harness.session_status", {"status": "busy"}))
    assert told.get(timeout=10) == ("harness.session_status", {"status": "busy"})
    assert connection.emit("frontend:subscribe_workspace", {"workspace_id": "w"})
    assert peer.receive() == (
        1,
        event("frontend:subscribe_workspace", {"workspace_id": "w"}),
    )


def test_it_tells_when_the_server_has_handled_an_event(app):
    connection, _, peer, _ = app
    handled = queue.Queue()

    connection.emit("one", {}, lambda: handled.put("one"))
    connection.emit("two", {}, lambda: handled.put("two"))

    assert peer.receive() == (1, '42/frontend,1["one", {}]')
    assert peer.receive() == (1, '42/frontend,2["two", {}]')
    peer.send("43/frontend,2[]")
    assert handled.get(timeout=10) == "two"
    peer.send("43/frontend,1[]")
    assert handled.get(timeout=10) == "one"


def test_it_comes_back_after_a_restart_and_remembers_the_gap(app):
    connection, server, peer, told = app
    peer.send(event("server:restarting", {}))
    assert told.get(timeout=10) == ("server:restarting", {})
    peer.send("41/frontend,")

    server.join()

    assert told.get(timeout=10) == ("connected", {})
    (gap,) = connection.gaps
    assert gap.reason == "the server restarts"
    assert connection.failures == []


def test_a_refused_connection_is_noted_and_tried_again(app, sockets, clock):
    connection, server, peer, told = app
    peer.close()
    sockets.next().refuse()
    server.join()

    assert told.get(timeout=10) == ("connected", {})
    (failure,) = connection.failures
    assert "502 Bad Gateway" in failure
    assert "Closed" in connection.gaps[0].reason
    assert clock.waited[-1] == 1.0


def test_a_token_that_is_over_is_renewed_by_a_request(app, monkeypatch):
    connection, server, peer, told = app
    asked = []
    monkeypatch.setattr(connection._api, "get", asked.append)
    peer.close()
    server.join('44/frontend,{"message":"Invalid or expired token"}')
    server.join()

    assert told.get(timeout=10) == ("connected", {})
    assert asked == ["/auth/me/"]
    assert "Invalid or expired token" in connection.failures[0]


def test_without_a_connection_nothing_is_sent(app):
    connection, _, _, _ = app
    connection.close()
    wait_for("the end", lambda: not connection.is_open(), 10)

    assert not connection.emit("frontend:subscribe_workspace", {})
