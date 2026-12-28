"""Tests for the order of the test, and for what ends it."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from live_update import trial as module
from live_update.api import Try
from live_update.installation import STEPS, everywhere
from live_update.machine import State
from live_update.realtime import Gap
from live_update.screen import Chat
from live_update.tools import CheckError
from live_update.trial import Trial, following
from live_update.user import ENGINES
from release.versions import required

OLD, NEW = required("1.4"), required("1.5")
QUIET = State((), (), (), memory=100, disk=100, connections=9)


class FakeInstallation:
    """An installation that updates to the release it is told of."""

    def __init__(self, version):
        self.version, self.steps, self.engines = version, [], set(ENGINES)

    def update(self, name="update"):
        def expect(status):
            assert status == 0
            self.version = NEW

        return SimpleNamespace(expect=expect)

    def versions(self):
        return everywhere(self.version)

    def alone(self):
        self.steps.append("alone")
        return {"started_at": "2026-01-01T12:00:00Z"}

    def moved(self):
        return self.engines

    def reached(self, step, run):
        self.steps.append(step)


class FakeLoad:
    """A load that finds what the test says."""

    problems_found = []

    def __init__(self, user, guest, name, *, full=True):
        self.name, self.full, self.done = name, full, []
        tries = [Try(0.0, "GET", "/old", 99.0, 200), Try(9e9, "GET", "/new", 0.5, 200)]
        self.traffic = SimpleNamespace(api=SimpleNamespace(tries=tries))
        self.steady = {one: SimpleNamespace(session=one) for one in ENGINES}
        self.screen = SimpleNamespace(
            chats={name: Chat(seen_at=[9e9, 9e9 + 4]) for name in ENGINES},
            connection=SimpleNamespace(gaps=[Gap(1.0, 2.0, "the server restarts")]),
            close=lambda: self.done.append("screen closed"),
        )
        self.terminal = SimpleNamespace(pauses=[0.1, 3.0])

    def open(self):
        self.done.append("open")

    def close(self):
        self.done.append("close")

    def deeds(self):
        names = [f"deed {number}" for number in range(9)]
        return [(name, lambda name=name: self.done.append(name)) for name in names]

    def problems(self):
        return self.problems_found


@pytest.fixture
def trial(tmp_path, monkeypatch):
    """Return a trial at the point where the workspace runs."""
    made = []
    workshop = SimpleNamespace(
        served=tmp_path, make=made.append, point=lambda: None, made=made
    )
    monkeypatch.setattr(module, "Workshop", lambda *_: workshop)
    monkeypatch.setattr(module, "Load", FakeLoad)
    monkeypatch.setattr(State, "read", lambda *_: QUIET)
    trial = Trial(tmp_path / "logs", 1, "built")
    parts = {
        "user": SimpleNamespace(),
        "guest": SimpleNamespace(brokers=lambda _: 1),
        "old": OLD,
    }
    for name, part in {**parts, "installation": FakeInstallation(OLD)}.items():
        monkeypatch.setattr(trial, name, part, raising=False)
    return trial


def test_an_update_under_load_is_reported(trial, capsys):
    trial._update()

    said = capsys.readouterr().out
    assert trial.workshop.made == [NEW]
    assert "1 requests, the longest 0.50 s: /new" in said
    assert "no connection for 2.0 s: the server restarts" in said
    assert "longest pause of codex: 4.0 s" in said
    assert "longest pause of the terminal: 3.0 s" in said
    assert "100 before" in said


def test_the_user_acts_during_steps_that_the_seed_picks(trial):
    load = FakeLoad(None, None, "x")

    trial._interfere(load, None)

    steps = [STEPS.index(step) for step in trial.installation.steps]
    assert steps == sorted(steps)
    assert len(set(steps)) > 1
    assert sorted(load.done) == [f"deed {number}" for number in range(9)]


@pytest.mark.parametrize("broken", ["work", "guest", "machine"])
def test_an_update_that_costs_something_is_a_failure(trial, monkeypatch, broken):
    if broken == "work":
        monkeypatch.setattr(FakeLoad, "problems_found", ["a word is missing"])
    elif broken == "guest":
        trial.guest.brokers = lambda _: 2
    else:
        states = iter([QUIET, replace(QUIET, files=("releases/1.4.partial",))])
        monkeypatch.setattr(State, "read", lambda *_: next(states))

    seen = r"a word is missing|only the terminal .*\nSeen: 2|1.4.partial is left over"
    with pytest.raises(CheckError, match=seen):
        trial._update()


def test_every_engine_has_to_hand_a_run_over(trial):
    trial.installation.engines = {"native", "codex"}

    with pytest.raises(CheckError, match="a run of every engine handed over"):
        trial._update()
    assert trial.installation.steps[-1] == "alone"


def test_the_first_run_has_to_do_exactly_what_it_was_told(trial, monkeypatch):
    script = module.Script("first", ())
    trial.user.timeline = lambda _: {"messages": []}
    trial.guest.run = lambda _: ""
    screen = SimpleNamespace(chats={"s": Chat(status="idle")})

    with pytest.raises(CheckError, match="first exactly as told"):
        trial._first(screen, "s", script)


def test_the_failures_come_last_and_only_when_wanted(trial, monkeypatch):
    done = []
    for name in ("_install", "_workspace", "_first_runs", "_update"):
        monkeypatch.setattr(trial, name, lambda name=name: done.append(name))

    class FakeFailures:
        def __init__(self, workshop, installation, user, load, watch, chance):
            done.append(load("light").full)

        def run(self):
            done.append("failures")

    monkeypatch.setattr(module, "Failures", FakeFailures)
    monkeypatch.setattr(module, "check_backup", lambda *_: done.append("restore"))
    trial._recorder = SimpleNamespace(open=lambda: None)

    trial.run(failures=False)
    assert done == ["_install", "_workspace", "_first_runs", "_update", "restore"]
    trial.run(failures=True)
    assert done[-2:] == [0, "failures"]


def test_the_end_keeps_the_logs_without_the_password(trial, monkeypatch, capsys):
    order = []
    trial._recorder = SimpleNamespace(close=lambda: order.append("recorder"))
    trial._server = SimpleNamespace(close=lambda: order.append("server"))
    monkeypatch.setattr(module.evidence, "collect", lambda *_: order.append("logs"))
    log = trial.logs / "installer.log"
    log.write_text(f"--admin-password {trial._password}")
    with trial.watch("a part"):
        pass

    trial.end()

    assert order == ["recorder", "server", "logs"]
    assert log.read_text() == "--admin-password (a secret)"
    assert not trial._work.exists()
    assert "0.0 s  a part" in capsys.readouterr().out


def test_a_release_of_main_follows_the_last_one():
    assert following(required("1.9")) == required("1.10")
