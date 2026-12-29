"""Tests for the failures: the releases that must not get anywhere, and the crashes."""

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from live_update.failures import Failures, broken_releases
from live_update.installation import STEPS, everywhere
from live_update.releases import GOOD
from live_update.tools import Chance, CheckError, Stopwatch
from release.versions import required
from repo_rules.repository import REPO_ROOT, run_program

APPLICATION = "class RunnerApplication:\n    async def start(self): ...\n"


class FakeWorkshop:
    """Remembers which releases were made and what installations were told."""

    def __init__(self):
        self.made, self.pointed = {required("1.1"): GOOD}, []

    def names(self, folder):
        return [f"{folder}/0001_initial.py", f"{folder}/0002_more.py", f"{folder}/x.py"]

    def read(self, path):
        return APPLICATION

    def make(self, version, change=GOOD):
        self.made[version] = change

    def point(self, withdrawn):
        self.pointed.append((max(self.made), list(withdrawn)))


class FakeRun:
    """An installer that ends with a status and leaves a log."""

    def __init__(self, status, log):
        self.status, self.log, self.killed = status, log, False

    def expect(self, status):
        if self.status != status:
            raise CheckError(f"{self.status} instead of {status}")

    def kill(self):
        self.killed = True


class FakeInstallation:
    """An installation that reacts to a release as it has to."""

    def __init__(self, workshop, folder):
        self._workshop, self._folder = workshop, folder
        self.serves = everywhere(required("1.1"))
        self.outcome, self.record, self.runs, self.steps = {}, {}, [], []
        #: How the next installers end; those not named end well.
        self.endings = {}

    def update(self, name="update"):
        version = max(self._workshop.made)
        status, step = self.endings.get(name, (0, ""))
        log = self._folder / f"{name}.log"
        log.write_text(
            f"by way of {', '.join(map(str, self._workshop.made))}: {step} broke"
        )
        if status == 0:
            self.serves = everywhere(version)
        elif status == 4:
            self.serves = {**everywhere(version), "runner": self.serves["runner"]}
        ended = {0: "done", 1: "rolled-back", 4: "incomplete"}.get(status, "")
        self.outcome = {"result": ended, "step": step, "reason": f"{step} broke"}
        run = FakeRun(status, log)
        self.runs.append((name, run))
        return run

    def versions(self):
        return dict(self.serves)

    def result(self):
        return self.outcome

    def journal(self):
        return self.record

    def reached(self, step, run):
        self.steps.append(step)

    def alone(self):
        self.steps.append("alone")


def light_load(problems=()):
    chatter = SimpleNamespace(scripts=[], problems=[])
    shell = SimpleNamespace(output=b"")

    def look():
        # Every look at the chat finds it further on.
        chatter.scripts += [1]
        shell.output += b"."
        return chatter.scripts

    class Chatter:
        problems = chatter.problems
        scripts = property(lambda _: look())

    closed = []
    return SimpleNamespace(
        open=lambda: None,
        close=lambda: closed.append(True),
        closed=closed,
        problems=lambda *, crashed=False: [p for p in problems if not crashed],
        chatter=Chatter(),
        terminal=shell,
        screen=SimpleNamespace(close=lambda: None),
    )


@pytest.fixture
def workshop():
    return FakeWorkshop()


@pytest.fixture
def installation(workshop, tmp_path):
    installation = FakeInstallation(workshop, tmp_path)
    installation.endings = {
        "broken-migration": (1, "migrate"),
        "broken-API": (1, "start"),
        "broken-worker": (1, "worker"),
        "broken-runner": (4, "runner"),
        "second": (75, ""),
    }
    return installation


@pytest.fixture
def loads():
    return []


class FakeUser:
    """Somebody whose workspace the runner leaves half way, or not."""

    def __init__(self):
        self.done = []

    def click(self, button):
        self.done.append(button)

    def wait_for_workspace(self, status="running", *, told=""):
        self.done.append((status, told[:25]))
        return {"status": status, "lifecycle_diagnostic": told}


@pytest.fixture
def user():
    return FakeUser()


@pytest.fixture
def failures(workshop, installation, user, loads, clock):
    def load(name):
        loads.append(light_load())
        return loads[-1]

    return Failures(workshop, installation, user, load, Stopwatch(), Chance(1))


def test_every_broken_part_is_broken_where_the_installer_has_to_notice(
    workshop, tmp_path
):
    migration, api, worker, runner = broken_releases(workshop)

    file = tmp_path / "9999_broken.py"
    line = re.sub(r"/app/\S+", str(file), migration.change.backend)
    run_program(["/bin/sh", "-c", line.removeprefix("RUN ")]).check_returncode()
    compile(file.read_text(), file, "exec")
    assert '("instance", "0002_more")' in file.read_text()
    for broken in (api, worker):
        line = re.sub(r"/app/\S+", str(file), broken.change.backend)
        run_program(["/bin/sh", "-c", line.removeprefix("RUN ")]).check_returncode()
        assert file.read_text().endswith('raise RuntimeError("broken on purpose")\n')
    ((path, source),) = runner.change.files.items()
    assert path == "runner/src/application.py"
    program = Path(tmp_path / "application.py")
    program.write_text(
        f"import asyncio\n{source}\nasyncio.run(RunnerApplication().start())\n"
    )
    ended = run_program([sys.executable, str(program)])
    assert b"RuntimeError: broken on purpose" in ended.stderr


def test_what_is_broken_is_there_in_this_checkout(workshop, monkeypatch):
    monkeypatch.setattr(workshop, "read", lambda path: (REPO_ROOT / path).read_text())

    _, *images, runner = broken_releases(workshop)

    for broken in images:
        file = broken.change.backend.partition("/app/")[2]
        assert (REPO_ROOT / "backend" / file).is_file()
    assert "runner/src/application.py" in runner.change.files


def test_broken_releases_are_withdrawn_one_after_the_other(
    failures, workshop, installation, loads
):
    failures._broken()

    made = [required(f"1.{minor}") for minor in (2, 3, 4, 5)]
    assert workshop.pointed == [(v, made[:n]) for n, v in enumerate(made)]
    assert installation.serves == {**everywhere(made[-1]), "runner": "1.1"}
    assert loads[0].closed == [True]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"serves": everywhere(required("1.9"))}, "the versions"),
        ({"outcome": {"result": "done"}}, "ended rolled-back"),
        ({"outcome": {"result": "rolled-back", "step": "x"}}, "the step migrate"),
        ({"record": {"step": "migrate"}}, "a closed update"),
    ],
)
def test_a_broken_release_that_leaves_traces_is_found(
    failures, installation, monkeypatch, change, expected
):
    update = installation.update

    def otherwise(name):
        run = update(name)
        for field, value in change.items():
            setattr(installation, field, value)
        return run

    monkeypatch.setattr(installation, "update", otherwise)
    with pytest.raises(CheckError, match=expected):
        failures._broken()


def test_a_reason_the_admin_does_not_see_is_found(failures, installation, monkeypatch):
    update = installation.update

    def silent(name):
        run = update(name)
        run.log.write_text("It failed")
        return run

    monkeypatch.setattr(installation, "update", silent)
    with pytest.raises(CheckError, match="the reason told to the admin"):
        failures._broken()


def test_an_installer_is_killed_in_a_step_of_chance_and_called_again(
    failures, installation, clock
):
    failures._cut_off()

    (first, killed), (second, _) = installation.runs
    assert (first, second) == ("cut-off", "again")
    assert killed.killed
    assert installation.steps[0] in STEPS
    assert 0 <= clock.waited[0] <= 3


def test_a_new_key_leads_through_the_release_that_brings_it(
    failures, workshop, installation
):
    failures._mandatory_stop()

    stop, goal = (workshop.made[required(name)] for name in ("1.2", "1.3"))
    assert (stop.signer, stop.keys) == ("active", ("active", "reserve"))
    assert (goal.signer, goal.keys) == ("reserve", ("reserve",))
    assert [name for name, _ in installation.runs] == ["stop", "second"]


def test_lost_work_ends_the_test(failures):
    failures.load = lambda _: light_load(["a word is missing"])

    with pytest.raises(CheckError, match="a word is missing"):
        failures._cut_off()


@pytest.mark.parametrize("signal", ["TERM", "KILL"])
def test_a_struck_part_has_to_come_back(
    failures, installation, programs, signal, tmp_path
):
    struck = tmp_path / "struck"
    installation.container = lambda service: f"{service}-1"
    answer = f"if [ -e '{struck}' ]; then echo new; else echo old; fi"
    programs.add("docker", f'case "$3" in *Pid*) echo 42 ;; *) {answer} ;; esac')
    programs.add("kill", f"touch '{struck}'")
    programs.add(
        "systemctl", f"case $1 in kill) touch '{struck}' ;; *) {answer} ;; esac"
    )

    failures._strike("API", signal)
    struck.unlink()
    failures._strike("runner", signal)

    assert f"kill -{signal} 42" in programs.calls
    unit = "opencuria-runner.service"
    kill = f"systemctl kill --kill-whom=main --signal={signal} {unit}"
    assert kill in programs.calls


def test_all_failures_run_one_after_the_other(failures, monkeypatch):
    done = []
    parts = ["_crashes", "_half_way", "_broken", "_cut_off", "_mandatory_stop"]
    for name in parts:
        monkeypatch.setattr(failures, name, lambda name=name: done.append(name))

    failures.run()

    assert done == parts


def test_a_workspace_left_half_way_needs_one_click(failures, monkeypatch, clock):
    struck = []
    monkeypatch.setattr(failures, "_strike", lambda *what: struck.append(what))

    failures._half_way()

    stopped = ("stopped", "Execution was interrupted")
    clicks = ["stop", stopped, "resume", stopped, "resume", ("running", "")]
    assert failures.user.done == clicks
    assert struck == [("runner", "KILL")] * 2
    assert all(0 < seconds < 2 for seconds in clock.waited)


def test_after_every_crash_people_go_on(failures, monkeypatch, loads):
    struck = []
    monkeypatch.setattr(failures, "_strike", lambda *what: struck.append(what))

    failures._crashes()

    parts, signals = ("API", "runner"), ("TERM", "KILL")
    assert struck == [(part, signal) for part in parts for signal in signals]
    assert loads[0].closed == [True]
