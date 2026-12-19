"""Which port a workspace process listens on, from ``ss`` and ``ps`` output."""

from __future__ import annotations

import pytest

from apps.gateway.services.listening_ports import (
    LISTENING_COMMAND,
    NO_PAGE,
    page_port,
    page_score,
    parse_listening,
)

SS = """\
LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=501,fd=14))
LISTEN 0 128      0.0.0.0:22   0.0.0.0:* users:(("sshd",pid=800,fd=3))
LISTEN 0 511      0.0.0.0:9229 0.0.0.0:* users:(("node",pid=1201,fd=21))
LISTEN 0 511            *:3000       *:* users:(("node",pid=1201,fd=19))
LISTEN 0 511  127.0.0.1:41235  0.0.0.0:* users:(("node",pid=1202,fd=20))
LISTEN 0 4096        [::]:8080    [::]:* users:(("docker-proxy",pid=950,fd=4))
"""
PS = """\
    1     1
  800   800
 1200  1200
 1201  1200
 1202  1200
  950   950
"""


def snapshot(sockets: str = SS, processes: str = PS, session: int = 1200):
    return parse_listening(f"{sockets}--opencuria-sessions--\n{processes}", session)


def test_ports_of_the_process_session_and_the_workspace():
    listening = snapshot()
    assert listening.alive is True
    # The session listens on its server, a debugger and a worker port.
    assert listening.owned == (3000, 9229, 41235)
    assert listening.ports == {53, 22, 9229, 3000, 41235, 8080}


def test_lowest_own_port_wins_without_an_explicit_port():
    assert snapshot().port_for(None) == 3000


def test_explicit_port_only_needs_to_listen_somewhere():
    # A container proxy serves 8080 for the process: it is still reachable.
    assert snapshot().port_for(8080) == 8080
    assert snapshot().port_for(5000) is None


def test_process_without_sockets_is_alive_but_has_no_port():
    listening = snapshot(session=1)
    assert listening.alive is True
    assert listening.owned == ()
    assert listening.port_for(None) is None


def test_vanished_session_and_missing_ps():
    assert snapshot(session=4242).alive is False
    assert snapshot(processes="").alive is None


def test_command_runs_ss_and_ps_in_one_shell():
    assert LISTENING_COMMAND[:2] == ["sh", "-c"]
    assert "ss -Hltnp" in LISTENING_COMMAND[2]
    assert "ps -e -o pid=,ppid=,sid=" in LISTENING_COMMAND[2]


#: pid ppid sid: two OpenCuria processes (1200 web, 1300 api), a dev server
#: of web that started a session of its own (1210), the desktop (700) and a
#: server the agent started by hand outside OpenCuria (900).
TREE = """\
    1     0     1
  700     1   700
  701   700   700
  900     1   900
 1200     1  1200
 1201  1200  1200
 1210  1201  1210
 1300     1  1300
 1301  1300  1300
"""
TREE_SOCKETS = """\
LISTEN 0 511 127.0.0.1:5900 0.0.0.0:* users:(("x11vnc",pid=701,fd=5))
LISTEN 0 511 127.0.0.1:9222 0.0.0.0:* users:(("chrome",pid=700,fd=9))
LISTEN 0 511 127.0.0.1:4000 0.0.0.0:* users:(("python3",pid=900,fd=3))
LISTEN 0 511 127.0.0.1:5173 0.0.0.0:* users:(("node",pid=1210,fd=20))
LISTEN 0 511 127.0.0.1:3001 0.0.0.0:* users:(("node",pid=1201,fd=21))
LISTEN 0 511 127.0.0.1:8000 0.0.0.0:* users:(("uvicorn",pid=1301,fd=7))
"""


def test_children_that_start_their_own_session_still_belong_to_the_process():
    listening = snapshot(TREE_SOCKETS, TREE, session=1200)
    assert listening.owned == (3001, 5173)
    assert listening.alive is True


def test_app_ports_are_ports_of_processes_opencuria_started():
    listening = parse_listening(
        f"{TREE_SOCKETS}--opencuria-sessions--\n{TREE}", None, (1200, 1300)
    )
    # The desktop (5900, 9222) and the hand-started server (4000) stay out.
    assert dict(listening.apps) == {3001: 1200, 5173: 1200, 8000: 1300}
    assert listening.owned == ()
    assert listening.alive is None
    assert listening.ports == {5900, 9222, 4000, 5173, 3001, 8000}


def test_the_shared_browser_devtools_port_is_never_forwarded():
    sockets = (
        "LISTEN 0 511 127.0.0.1:39222 0.0.0.0:* "
        'users:(("chrome",pid=1210,fd=9))\n' + TREE_SOCKETS
    )
    listening = parse_listening(
        f"{sockets}--opencuria-sessions--\n{TREE}", 1200, (1200,)
    )
    # Even a browser a started process launched keeps its DevTools private.
    assert 39222 not in listening.ports
    assert 39222 not in listening.apps
    assert listening.port_for(39222) is None


def test_older_probes_without_parents_still_parse():
    listening = snapshot(SS, "1200 1200\n1201 1200\n", session=1200)
    assert listening.owned == (3000, 9229)


@pytest.mark.parametrize(
    ("head", "score"),
    [
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<!doctype",
            0,
        ),
        (b"HTTP/1.1 302 Found\r\nLocation: /login\r\n\r\n", 1),
        (b"HTTP/1.1 404 Not Found\r\ncontent-type: text/html\r\n\r\n", 2),
        (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{}", 3),
        (b"HTTP/1.1 426 Upgrade Required\r\n\r\n", 3),
        (b"SSH-2.0-OpenSSH_9.6\r\n", NO_PAGE),
        (b"", NO_PAGE),
    ],
)
def test_ports_are_ranked_by_their_start_page(head, score):
    assert page_score(head) == score


def test_the_port_that_serves_pages_wins():
    # An API on 3001 (JSON), the dev server on 5173 (HTML), HMR on 24678.
    assert page_port({3001: 3, 5173: 0, 24678: 3}) == 5173
    assert page_port({8000: 2, 8001: 2}) == 8000
    assert page_port({}) is None
