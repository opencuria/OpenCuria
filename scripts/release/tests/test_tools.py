"""Tests for starting the programs of a release (sh stands in for them)."""

import pytest

from release import tools
from release.tools import ReleaseError, error, notice, run, warning


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    monkeypatch.setattr(tools, "PAUSES", (0.0, 0.0))


def counting(tmp_path, code):
    """Return a program that counts its starts and then runs *code*."""
    return ["sh", "-c", f'echo x >>"{tmp_path}/starts"; {code}']


def starts(tmp_path):
    return (tmp_path / "starts").read_text().count("x")


def test_a_program_gets_its_input_and_returns_its_output(tmp_path):
    assert run(["cat"], stdin=b"text") == b"text"
    assert run(["pwd"], root=tmp_path).decode().strip() == str(tmp_path)


def test_a_failure_tells_the_reason_but_never_the_input(tmp_path):
    with pytest.raises(ReleaseError) as problem:
        run(["sh", "-c", "cat >/dev/null; echo no luck >&2; exit 3"], stdin=b"secret")

    assert "no luck" in str(problem.value)
    assert "secret" not in str(problem.value)


def test_a_missing_program_is_named():
    with pytest.raises(ReleaseError, match="no-such-program is not installed"):
        run(["no-such-program"])


def test_a_change_is_never_tried_twice(tmp_path):
    with pytest.raises(ReleaseError):
        run(counting(tmp_path, "exit 1"))

    assert starts(tmp_path) == 1


def test_a_repeatable_request_survives_two_failures(tmp_path):
    code = f'[ "$(wc -l <"{tmp_path}/starts")" -eq 3 ] && echo done'

    assert run(counting(tmp_path, code), repeat=True) == b"done\n"


def test_a_repeatable_request_gives_up(tmp_path):
    with pytest.raises(ReleaseError):
        run(counting(tmp_path, "exit 1"), repeat=True)

    assert starts(tmp_path) == 3


def test_that_something_does_not_exist_is_an_answer(tmp_path):
    code = "echo 'x: not found' >&2; exit 1"

    assert run(counting(tmp_path, code), repeat=True, absent="not found") == b""
    assert starts(tmp_path) == 1


def test_messages_for_the_ci_run_stay_on_one_line(capsys):
    notice("first\nsecond")
    warning("100%")
    error("a\r\nb")

    assert capsys.readouterr().out.splitlines() == [
        "::notice::first%0Asecond",
        "::warning::100%25",
        "::error::a%0D%0Ab",
    ]
