"""Credentials never reach runner logs or replies through URLs or git output."""

from __future__ import annotations

import pytest

from src.services.git.protocol import redact_git_output
from src.services.workspace_helpers import redact_credentials


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "https://oauth2:glpat-AbC_1-2@gitlab.com/o/r.git",
            "https://***@gitlab.com/o/r.git",
        ),
        ("ssh://deploy:pw@git.example.com/r.git", "ssh://***@git.example.com/r.git"),
        ("http://u:p@ss@host/x denied", "http://***@host/x denied"),
        ("token ghp_abc123 and ghs_def", "token *** and ***"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("", ""),
    ],
)
def test_redact_credentials(text: str, expected: str) -> None:
    assert redact_credentials(text) == expected


def test_git_redaction_uses_the_shared_helper_and_stays_bounded() -> None:
    text = "fatal: https://ci:secret@git.example.com/r.git " + "x" * 20_000
    redacted = redact_git_output(text)
    assert "secret" not in redacted
    assert redacted.startswith("fatal: https://***@git.example.com/r.git")
    assert redacted.endswith("…[truncated]")
