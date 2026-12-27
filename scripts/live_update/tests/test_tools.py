"""Tests for waiting, asking and telling."""

import sys

import pytest

from live_update.tools import (
    Chance,
    CheckError,
    Stopwatch,
    ask,
    expect,
    start,
    tail,
    wait_for,
)


def test_an_expectation_says_what_was_seen_instead():
    expect(1, "something true")

    with pytest.raises(CheckError, match="Expected: a runner\nSeen: none"):
        expect([], "a runner", "none")


def test_waiting_returns_what_was_found(clock):
    answers = iter([None, "", "there"])

    assert wait_for("it", lambda: next(answers), 60) == "there"
    assert clock.waited == [0.5, 0.5]


def test_waiting_has_a_limit_and_says_what_there_was(clock):
    with pytest.raises(CheckError, match="within 0 s: a runner\nSeen: an old one"):
        wait_for("a runner", lambda: False, 0, seen=lambda: "an old one")


def test_a_program_answers_fails_or_may_fail():
    failing = [sys.executable, "-c", "import sys; print('no'); sys.exit(3)"]

    assert ask([sys.executable, "-c", "print('yes')"]) == "yes"
    assert ask(failing, fails=True) == "no"
    with pytest.raises(CheckError, match=r"failed \(3\): no"):
        ask(failing)


def test_a_program_that_hangs_is_a_finding():
    hanging = [sys.executable, "-c", "import threading; threading.Event().wait()"]

    with pytest.raises(CheckError, match="gave no answer in 0 s"):
        ask(hanging, seconds=0.2)


def test_a_started_program_writes_to_its_log(tmp_path):
    log = tmp_path / "log"
    code = "import os; print(os.environ['NAME'], os.getpid() == os.getpgid(0))"

    assert start([sys.executable, "-c", code], log, {"NAME": "me"}).wait(20) == 0

    assert tail(log) == f"the end of {log}:\nme True"


def test_the_same_seed_brings_the_same_chances_again():
    def draw(seed):
        chance = Chance(seed)
        return [(chance.one_of("abcde"), chance.seconds(2, 3)) for _ in range(200)]

    assert draw(7) == draw(7) != draw(8)
    assert {letter for letter, _ in draw(7)} == set("abcde")
    assert all(2 <= seconds < 3 for _, seconds in draw(7))
    assert len({seconds for _, seconds in draw(7)}) == 200


def test_the_stopwatch_measures_and_announces_even_what_fails(capsys):
    watch = Stopwatch()
    with watch("one"):
        pass
    with pytest.raises(ValueError, match="broken"), watch("two"):
        raise ValueError("broken")

    assert [name for name, _ in watch.laps] == ["one", "two"]
    assert "== two\n   failed after" in capsys.readouterr().out
