"""Tests for the server of the stand-in model."""

import http.client
import json
import threading

import pytest

from live_update.model.script import Script, Step
from live_update.model.server import CODEX_MODEL, NATIVE_MODEL, StandIn

SCRIPT = Script("turn", (Step(words=1, pause=0),))


@pytest.fixture
def server(tmp_path):
    (tmp_path / "releases").mkdir()
    (tmp_path / "releases" / "main.json").write_text('{"version": "1.1"}')
    server = StandIn("127.0.0.1", 0, tmp_path, tmp_path / "journal")
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def ask(server, method, path, body=None):
    connection = http.client.HTTPConnection(*server.server_address, timeout=10)
    data = None if body is None else json.dumps(body).encode()
    connection.request(method, path, data)
    answer = connection.getresponse()
    content = answer.read().decode()
    connection.close()
    return answer.status, content


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/v1/chat/completions",
            {"messages": [{"role": "user", "content": SCRIPT.prompt}]},
        ),
        (
            "/v1/messages?beta=true",
            {"messages": [{"role": "user", "content": SCRIPT.prompt}]},
        ),
        ("/v1/responses", {"input": [{"role": "user", "content": SCRIPT.prompt}]}),
    ],
)
def test_every_protocol_answers_with_the_script(server, path, body):
    status, content = ask(server, "POST", path, {**body, "tools": [{}]})

    assert status == 200
    assert "turn.0.0 " in content
    (entry,) = map(json.loads, server.journal.read_text().splitlines())
    assert (entry["path"], entry["name"]) == (path.partition("?")[0], "turn")
    assert SCRIPT.prompt not in server.journal.read_text()


def test_it_lists_its_models_for_both_programs(server):
    status, content = ask(server, "GET", "/v1/models?client_version=1")

    models = json.loads(content)
    assert status == 200
    assert [model["id"] for model in models["data"]] == [NATIVE_MODEL, CODEX_MODEL]
    assert [model["slug"] for model in models["models"]] == [f"~{CODEX_MODEL}"]


def test_it_serves_the_releases_and_nothing_else_of_its_directory(server):
    assert ask(server, "GET", "/releases/main.json") == (200, '{"version": "1.1"}')
    assert ask(server, "GET", "/releases/missing.json")[0] == 404
    assert ask(server, "GET", "/journal") == (200, "{}")
    assert ask(server, "POST", "/v1/credits", {}) == (200, "{}")


def test_who_leaves_in_the_middle_is_noted_and_hurts_nobody(server):
    slow = Script("slow", (Step(words=40, pause=0.05),))
    body = {"messages": [{"role": "user", "content": slow.prompt}], "tools": [{}]}
    connection = http.client.HTTPConnection(*server.server_address, timeout=10)
    connection.request("POST", "/v1/chat/completions", json.dumps(body).encode())
    connection.getresponse().read(10)
    connection.close()

    for _ in range(100):
        if "left" in server.journal.read_text():
            break
        server.clock.wait(0.1)

    assert "left" in server.journal.read_text()
    assert ask(server, "GET", "/v1/models")[0] == 200
