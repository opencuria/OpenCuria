"""Fixed public recovery guidance, separate from secret-bearing protocol errors."""

from __future__ import annotations


class CodexRecoveryError(RuntimeError):
    """A safe actionable failure; native workspace side effects are not retried."""


#: Ends the message of a turn that broke off in the middle.
NOT_CHECKPOINTED = (
    "execution was not checkpointed. "
    "Workspace effects may remain; fork or start a new conversation."
)
#: The message of a turn that broke off before Codex began it.
NOT_BEGUN = (
    "Codex could not begin the turn, so nothing was carried out. "
    "Send your message again."
)
