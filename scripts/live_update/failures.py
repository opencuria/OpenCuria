"""What must not hurt anybody: crashes, broken releases and an update that is cut off."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from live_update.installation import RUNNER, STEPS, Installation, everywhere
from live_update.load import Load
from live_update.releases import Change, Workshop
from live_update.tools import CLOCK, Chance, Stopwatch, ask, expect, tail, wait_for
from live_update.user import User
from release.tools import say
from release.versions import Version

#: The exit status of an installer whose release serves although a step failed, and of
#: one that found another one at work.
_INCOMPLETE, _BUSY = 4, 75
#: What the user reads once it is certain what became of an action.
_INTERRUPTED = "Execution was interrupted. The runner verified that it has ended"
_REASON = "broken on purpose"
_RAISE = f'raise RuntimeError("{_REASON}")'
_COMMANDS = "/app/config/management/commands"


@dataclass(frozen=True)
class Broken:
    """A release that must not get anywhere."""

    name: str
    change: Change
    #: Where the installer has to notice, and how it ends then.
    step: str
    status: int = 1


def broken_releases(workshop: Workshop) -> list[Broken]:
    """Return a release for each part that can be broken."""
    migrations = "backend/apps/instance/migrations"
    last = max(
        PurePosixPath(path).stem
        for path in workshop.names(migrations)
        if PurePosixPath(path).name[:4].isdigit()
    )
    migration = (
        "from django.db import migrations\\n"
        "class Migration(migrations.Migration):\\n"
        f'    dependencies = [("instance", "{last}")]\\n'
        f'    operations = [migrations.RunSQL("SELECT {_REASON}")]\\n'
    )
    main = "runner/src/application.py"
    return [
        Broken(
            "migration",
            Change(
                f"RUN printf '{migration}' >/app/apps/instance/migrations/9999_broken.py"
            ),
            "migrate",
        ),
        Broken("API", Change(f"RUN echo '{_RAISE}' >>/app/config/asgi.py"), "start"),
        Broken(
            "worker",
            Change(f"RUN echo '{_RAISE}' >>{_COMMANDS}/execute_harness.py"),
            "worker",
        ),
        Broken(
            "runner",
            Change(files={main: _fails_when_it_runs(workshop.read(main))}),
            "runner",
            _INCOMPLETE,
        ),
    ]


def _fails_when_it_runs(source: str) -> str:
    """Return a runner that loads and shows its help, but never connects."""
    expect("    async def start(self)" in source, "a runner that is started", source)
    broken = f"async def _broken(*_: object) -> None:\n    {_RAISE}"
    return f"{source}\n\n{broken}\n\n\nRunnerApplication.start = _broken\n"


@dataclass
class Failures:
    """One failure after the other on an installation that works, under load."""

    workshop: Workshop
    installation: Installation
    user: User
    #: Starts, under a name, what goes on beside a failure.
    load: Callable[[str], Load]
    watch: Stopwatch
    chance: Chance
    withdrawn: list[Version] = field(default_factory=list[Version])

    def run(self) -> None:
        """Do them all; every one leaves an installation that works."""
        self._crashes()
        self._half_way()
        self._broken()
        self._cut_off()
        self._mandatory_stop()

    # -- crashes -----------------------------------------------------------------------

    def _crashes(self) -> None:
        load = self.load("crash")
        load.open()
        for part in ("API", "runner"):
            for signal in ("TERM", "KILL"):
                with self.watch(f"{signal} to the {part}"):
                    self._strike(part, signal)
                    self._goes_on(load)
        self._closed(load, crashed=True)

    def _strike(self, part: str, signal: str) -> None:
        """End a part and wait until another process does its work."""
        if part == "API":
            container = self.installation.container("backend")
            shown = ["docker", "inspect", "--format", "{{.State.StartedAt}}", container]
            before = ask(shown)
            # Docker takes a signal it sent itself for a wish of the admin.
            process = ask(
                ["docker", "inspect", "--format", "{{.State.Pid}}", container]
            )
            ask(["kill", f"-{signal}", process])
        else:
            shown = ["systemctl", "show", "--property", "ExecMainPID", RUNNER]
            before = ask(shown)
            ask(["systemctl", "kill", "--kill-whom=main", f"--signal={signal}", RUNNER])
        wait_for(
            f"a new {part}", lambda: ask(shown) != before, 120, seen=lambda: before
        )

    def _goes_on(self, load: Load) -> None:
        """Expect that a message is answered and the terminal goes on."""
        sent = len(load.chatter.scripts)
        shell = load.terminal
        shown = len(shell.output) if shell else 0
        wait_for(
            "a chat that is answered, and a terminal that goes on",
            lambda: (
                len(load.chatter.scripts) > sent + 1
                and shell is not None
                and len(shell.output) > shown
            ),
            180,
            seen=load.chatter.problems.copy,
        )

    def _closed(self, load: Load, *, crashed: bool = False) -> None:
        load.close()
        self.installation.alone()
        wrong = load.problems(crashed=crashed)
        expect(not wrong, "nothing lost or doubled", "\n".join(wrong))
        load.screen.close()

    def _half_way(self) -> None:
        """Kill the runner while it stops and while it starts the workspace.

        What became of the machine is then found out, not guessed: it is off, the user
        reads why, and one click on Start is enough.
        """
        for button in ("stop", "resume"):
            with self.watch(f"KILL to the runner during a {button} of the workspace"):
                self.user.click(button)
                CLOCK.wait(self.chance.seconds(0.2, 1.5))
                self._strike("runner", "KILL")
                seen = self.user.wait_for_workspace("stopped", told=_INTERRUPTED)
                say(f"   the reason was: {seen['lifecycle_diagnostic']}")
        with self.watch("one click on Start"):
            self.user.click("resume")
            self.user.wait_for_workspace()

    # -- releases that do not work -------------------------------------------------------

    def _next(self) -> Version:
        newest = max(self.workshop.made)
        return Version(newest.major, newest.minor + 1)

    def _broken(self) -> None:
        load = self.load("broken")
        load.open()
        for broken in broken_releases(self.workshop):
            version, before = self._next(), self.installation.versions()
            with self.watch(f"update to {version}, whose {broken.name} is broken"):
                self.workshop.make(version, broken.change)
                self.workshop.point(self.withdrawn)
                run = self.installation.update(f"broken-{broken.name}")
                run.expect(broken.status)
                self._was_refused(broken, version, before, run.log.read_text("utf-8"))
                self._goes_on(load)
            self.withdrawn.append(version)
        self._closed(load)

    def _was_refused(
        self, broken: Broken, version: Version, before: dict[str, str], log: str
    ) -> None:
        result, after = self.installation.result(), self.installation.versions()
        ended = "incomplete" if broken.status == _INCOMPLETE else "rolled-back"
        expect(result["result"] == ended, f"an update that ended {ended}", result)
        named = result["step"] if broken.status == 1 else result["reason"]
        expect(broken.step in named, f"the step {broken.step} as the reason", result)
        expect(result["reason"] in log, "the reason told to the admin", log)
        kept = before
        if broken.status == _INCOMPLETE:
            kept = {**everywhere(version), "runner": before["runner"]}
        expect(after == kept, f"the versions {kept}", after)
        expect(not self.installation.journal(), "a closed update", "one still open")
        say(f"   the reason was: {result['reason']}")

    # -- an installer that dies, and a second one -------------------------------------------

    def _cut_off(self) -> None:
        load, version = self.load("cut-off"), self._next()
        load.open()
        self.workshop.make(version)
        self.workshop.point(self.withdrawn)
        step = self.chance.one_of(STEPS)
        with self.watch(f"SIGKILL of the update to {version} in the step {step}"):
            run = self.installation.update("cut-off")
            self.installation.reached(step, run)
            CLOCK.wait(self.chance.seconds(0, 3))
            run.kill()
            say(f"   it was at {self.installation.journal()}")
        with self.watch(f"the same update to {version} again"):
            self.installation.update("again").expect(0)
        self._runs(version)
        self._closed(load)

    def _runs(self, version: Version) -> None:
        seen = self.installation.versions()
        expect(seen == everywhere(version), f"every part runs {version}", seen)

    def _mandatory_stop(self) -> None:
        """Replace the signing key: the way leads through the release that brings it."""
        stop = self._next()
        self.workshop.make(stop, Change(keys=("active", "reserve")))
        self.workshop.point(self.withdrawn)
        goal = self._next()
        self.workshop.make(goal, Change(signer="reserve", keys=("reserve",)))
        self.workshop.point(self.withdrawn)
        with self.watch(f"update to {goal} across {stop}, and a second installer"):
            run = self.installation.update("stop")
            self.installation.reached("migrate", run)
            began = time.monotonic()
            second = self.installation.update("second")
            second.expect(_BUSY)
            expect(time.monotonic() - began < 30, "a second installer refused at once")
            run.expect(0)
        log = run.log.read_text("utf-8")
        expect(f"{stop}" in log, f"an update by way of {stop}", tail(run.log))
        self._runs(goal)
