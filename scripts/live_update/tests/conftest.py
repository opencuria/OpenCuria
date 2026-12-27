"""What several tests of this package need."""

import os

import pytest

from live_update.api import Account, Api
from live_update.tests.fakes import Programs, Sockets, Web


class Clock:
    """Lets waiting take no time, and remembers how long it would have taken."""

    def __init__(self):
        self.waited = []

    def wait(self, seconds):
        self.waited.append(seconds)


@pytest.fixture(autouse=True)
def scratch(tmp_path_factory, monkeypatch):
    """Keep what the program puts into temporary directories with the test."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path_factory.mktemp("scratch")))


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """Return stand-ins for programs of the machine, found before the real ones."""
    programs = Programs(tmp_path / "programs")
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{programs.directory}{os.pathsep}{path}")
    return programs


@pytest.fixture
def web():
    web = Web()
    yield web
    web.close()


@pytest.fixture
def sockets():
    sockets = Sockets()
    yield sockets
    sockets.close()


@pytest.fixture
def api(web):
    return Api("127.0.0.1", web.port, Account("a@example.com", "secret", "token"))


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    for module in ("tools", "api", "realtime", "failures"):
        monkeypatch.setattr(f"live_update.{module}.CLOCK", clock)
    return clock
