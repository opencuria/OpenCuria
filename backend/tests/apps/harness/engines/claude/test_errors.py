"""Claude transcript recovery errors tell the user what to do, never the contents."""

from __future__ import annotations

from apps.harness.engines.claude.errors import ClaudeTranscriptError


def test_the_error_names_the_reason_and_the_way_forward():
    error = ClaudeTranscriptError("is missing")
    assert isinstance(error, RuntimeError)
    assert str(error) == (
        "Claude transcript is missing. Fork this conversation or start a new "
        "session to continue; the existing conversation has not been reset."
    )
