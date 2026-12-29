"""Tests for the command."""

import pytest

from live_update import __main__ as command
from live_update.tools import CheckError


class FakeTrial:
    """A trial that ends as the test says."""

    made = []
    problem = None

    def __init__(self, logs, seed, images):
        self.logs, self.seed, self.done = logs, seed, []
        FakeTrial.made.append(self)

    def run(self, *, failures):
        self.done.append(failures)
        if self.problem:
            raise self.problem

    def end(self):
        self.done.append("end")


@pytest.fixture
def trials(monkeypatch):
    """Let the test run, whatever this machine is."""
    monkeypatch.setattr(command.machine, "refusal", lambda **_: "")
    monkeypatch.setattr(command, "Trial", FakeTrial)
    monkeypatch.setattr(FakeTrial, "made", [])
    monkeypatch.setattr(FakeTrial, "problem", None)
    return FakeTrial.made


def test_nothing_happens_on_a_machine_that_somebody_needs(monkeypatch, capsys):
    monkeypatch.setattr(command, "Trial", None)
    asked = {}
    monkeypatch.setattr(
        command.machine, "refusal", lambda **how: asked.update(how) or "Not here"
    )

    assert command.main([]) == 2
    assert asked == {"declared": False}
    assert "Not here" in capsys.readouterr().out


def test_a_run_says_how_to_repeat_it(trials, tmp_path, capsys):
    folder = str(tmp_path)

    assert command.main(["--throwaway", "--seed", "7", "--logs", folder]) == 0
    assert (trials[0].seed, trials[0].logs) == (7, tmp_path)
    assert trials[0].done == [True, "end"]
    assert f"The seed is 7; the logs are in {folder}" in capsys.readouterr().out


def test_the_failures_can_be_left_out(trials, tmp_path):
    options = ["--throwaway", "--logs", str(tmp_path), "--only", "update"]

    assert command.main(options) == 0
    assert trials[0].done == [False, "end"]


def test_what_was_wrong_ends_the_run_and_is_named_with_the_logs(
    trials, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(FakeTrial, "problem", CheckError("Expected: a word"))

    assert command.main(["--throwaway", "--logs", str(tmp_path)]) == 1
    assert trials[0].done[-1] == "end"
    said = capsys.readouterr().out
    assert "::error::Expected: a word%0AThe logs are in" in said
