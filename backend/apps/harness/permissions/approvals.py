"""What a tool wants the user to approve before one of its calls runs."""

from __future__ import annotations

from dataclasses import dataclass

from .scopes import permission_scope

_TITLE_CHARS = 240


@dataclass(frozen=True)
class Approval:
    """One call that needs the user's approval."""

    #: What the call does, for the user.
    reason: str
    #: Exactly what is approved and for whom. A remembered approval covers nothing
    #: else. Only its fingerprint is stored, so it may hold prompts and secrets.
    subject: str = ""

    def action(self, action: str) -> str:
        """Return what the user reads: the tool's *action* and the reason."""
        return f"{action}: {self.reason}" if action else self.reason

    def scope(self, action: str, display: str) -> str:
        """Return what the answer covers; *display* is the action as it is shown."""
        exact = self.action(action)
        return permission_scope(
            f"{exact}\n{self.subject}" if self.subject else exact, display
        )

    def title(self, title: str) -> str:
        """Return the title of the request."""
        return f"{title}: {self.reason}"[:_TITLE_CHARS]
