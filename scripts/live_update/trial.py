"""The test from beginning to end: install, load, update, break, check."""

from __future__ import annotations

import secrets
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

from live_update import evidence
from live_update.api import Account, Api
from live_update.failures import Failures
from live_update.guest import EFFECTS, effects
from live_update.installation import (
    ADMIN,
    DIRECTORY,
    RUNNER,
    STEPS,
    Installation,
    Run,
    everywhere,
)
from live_update.load import Load, once, pauses, said, wrong_calls, wrong_words
from live_update.machine import SERVER, Gauge, Guest, Server, State, memory_in_use
from live_update.model.script import Call, Script, Step
from live_update.releases import Workshop
from live_update.restore import FirstRuns, check_backup
from live_update.screen import Screen
from live_update.tools import Chance, Stopwatch, ask, expect, wait_for
from live_update.user import ENGINES, User
from release.tools import say
from release.versions import Version

MODEL = f"http://{SERVER}"


class Trial:
    """One run of the test on one machine."""

    def __init__(self, logs: Path, seed: int, images: str) -> None:
        logs.mkdir(parents=True, exist_ok=True)
        self.logs = logs
        self.chance = Chance(seed)
        self.watch = Stopwatch()
        self._work = Path(tempfile.mkdtemp(prefix="live-update-"))
        self.workshop = Workshop(self._work, images)
        self._server = Server(logs, self.workshop.served)
        self._recorder = evidence.Recorder(logs)
        password = secrets.token_urlsafe(24)
        self.installation = Installation(logs, password)
        self._password = password

    def run(self, *, failures: bool) -> None:
        """Do everything; the first thing that is wrong ends it."""
        self._recorder.open()
        self._install()
        self._workspace()
        first = self._first_runs()
        self._update()
        with self.watch("restore the database backup in isolation"):
            check_backup(DIRECTORY, self.old, following(self.old), first)
        if failures:
            parts = (self.workshop, self.installation, self.user, self._load)
            Failures(*parts, self.watch, self.chance).run()

    def end(self) -> None:
        """Collect the logs and stop what the test started besides the installation."""
        self._recorder.close()
        self._server.close()
        evidence.collect(self.logs, DIRECTORY, RUNNER)
        evidence.redact(self.logs, [self._password])
        shutil.rmtree(self._work)
        for name, seconds in self.watch.laps:
            say(f"{seconds:8.1f} s  {name}")

    # -- the beginning ---------------------------------------------------------------

    def _install(self) -> None:
        workshop, installation = self.workshop, self.installation
        with self.watch("build the images"):
            workshop.build()
        self.old, base = workshop.first
        with self.watch(f"make the release {self.old}"):
            workshop.make(self.old, base=base)
            workshop.point()
            self._server.open()
        with self.watch(f"install {self.old}"):
            script = self._work / "install.sh"
            script.write_text(workshop.read("install.sh"), encoding="utf-8")
            installation.install(script).expect(0)
        with self.watch("apply the settings"):
            installation.configure()
            installation.update("settings").expect(0)
        expect(
            installation.versions() == everywhere(self.old),
            f"every part runs {self.old}",
            installation.versions(),
        )
        host = (
            ask(["ip", "-4", "route", "get", "192.0.2.1"]).split(" src ")[1].split()[0]
        )
        self.api = Api(host, 80, Account(ADMIN, self._password))
        self.api.sign_in()
        self.user = User(self.api)

    def _workspace(self) -> None:
        with self.watch("build a workspace image"):
            self.user.settle(MODEL)
            image = self.user.image(MODEL)
        with self.watch("create a workspace"):
            workspace = self.user.create_workspace(image)
        self.guest = Guest(workspace)
        say(f"The guest: {self.guest.memory()} MB")

    def _first_runs(self) -> FirstRuns:
        """Let every engine do something once: this installs its program, too."""
        sessions: list[str] = []
        screen = Screen(self.api, self.user.workspace)
        screen.open()
        with self.watch("a first run of every engine"):
            for engine in ENGINES:
                key = f"first-{engine}"
                script = Script(key, (Step(calls=(Call("effect", key),)), Step()))
                session = self.user.chat(engine, script)
                self._first(screen, session, script)
                sessions.append(session)
        screen.close()
        expect(not screen.problems, "everything on the screen", screen.problems)
        return FirstRuns(self.user.workspace, tuple(sessions))

    def _first(self, screen: Screen, session: str, script: Script) -> None:
        def look() -> bool:
            chat = screen.chats.get(session)
            return chat is not None and chat.status == "idle"

        def seen() -> object:
            return self.user.timeline(session)

        wait_for(f"the end of {script.name}", look, 600, seen=seen)
        timeline = self.user.timeline(session)
        wrong = wrong_words(script, [], said(timeline)) + wrong_calls(script, timeline)
        wrong += once(script.name, effects(self.guest.run(f"cat {EFFECTS}")))
        expect(not wrong, f"{script.name} exactly as told", f"{wrong} in {timeline}")

    # -- the update --------------------------------------------------------------------

    def _update(self) -> None:
        """Update under load, as an admin does while people work."""
        installation, new = self.installation, following(self.old)
        with self.watch(f"make the release {new}"):
            self.workshop.make(new)
            self.workshop.point()
        before = State.read(DIRECTORY)
        load = Load(self.user, self.guest, "update")
        with self.watch("put the load on"):
            load.open()
        busy, began, gauge = memory_in_use(), time.time(), Gauge()
        with self.watch(f"update from {self.old} to {new} under load"), gauge:
            run = installation.update()
            self._interfere(load, run)
            run.expect(0)
        expect(
            installation.versions() == everywhere(new),
            f"every part runs {new}",
            installation.versions(),
        )
        # The worker before keeps a run for as long as a command of it goes on.
        with self.watch("everything comes to its end"):
            load.close()
        with self.watch("the old worker ends"):
            worker = installation.alone()
        since = datetime.fromisoformat(str(worker["started_at"])).timestamp()
        kept = self.guest.brokers(time.time() - since)
        expect(kept == 1, "only the terminal is older than the new worker", kept)
        moved = installation.moved()
        expect(moved == set(ENGINES), "a run of every engine handed over", moved)
        wrong = load.problems()
        expect(not wrong, "nothing lost, doubled or refused", "\n".join(wrong))
        load.screen.close()
        self._report(load, began)
        after = State.read(DIRECTORY)
        say(
            f"MB of memory without the guest: {before.memory} before, {busy} under load, "
            f"{gauge.peak} at most during the update, {after.memory} afterwards"
        )
        left = before.left_behind(after, self.old, new)
        expect(not left, "nothing left behind", "\n".join(left))

    def _load(self, name: str) -> Load:
        """Return what goes on beside the failures: short, but a bit of everything."""
        return Load(self.user, self.guest, name, full=False)

    def _interfere(self, load: Load, run: Run) -> None:
        """Do what the user still has to do, each at a step that chance picks."""
        plan = [(self.chance.one_of(STEPS), what, do) for what, do in load.deeds()]
        for step, what, do in sorted(plan, key=lambda one: STEPS.index(one[0])):
            self.installation.reached(step, run)
            say(f"   the user {what} during {step}")
            do()

    def _report(self, load: Load, began: float) -> None:
        """Say how much of the update a user noticed."""
        tries = [one for one in load.traffic.api.tries if one.at >= began]
        longest = max(tries, key=lambda one: one.seconds)
        say(
            f"{len(tries)} requests, the longest {longest.seconds:.2f} s: {longest.path}"
        )
        for gap in load.screen.connection.gaps:
            say(f"no connection for {gap.seconds:.1f} s: {gap.reason}")
        for engine in ENGINES:
            chat = load.screen.chats[load.steady[engine].session]
            say(f"longest pause of {engine}: {pauses(chat, began):.1f} s")
        if load.terminal:
            say(f"longest pause of the terminal: {max(load.terminal.pauses):.1f} s")


def following(version: Version) -> Version:
    """Return the release that follows a release of main."""
    return Version(version.major, version.minor + 1)
