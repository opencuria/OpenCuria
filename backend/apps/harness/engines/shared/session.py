"""The session of Claude Code or Codex that a chat goes on with.

The record that the program itself keeps in the workspace is the original, and the
program always goes on right there. OpenCuria stores the id of the session with the
chat, and whether a turn is under way in it:

* A turn whose end nobody saw broke off. The next one goes on in the same session,
  and the model is told that it cannot rely on what it sees of that turn.
* A session whose record is gone, as after a reset of the workspace, is replaced by
  a new one that is told of the chat so far. So is one the program refuses.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import structlog

from apps.harness.contracts.handover import HandoverFailedError
from apps.harness.json_types import is_object
from apps.harness.providers.base import LLMMessage

from .observers import BindingCallback
from .retelling import recall, retell
from .session_files import SessionFiles

log = structlog.get_logger(__name__)

#: The key of the chat's engine state that names its session.
STATE_KEY = "session"


class SessionRefusedError(RuntimeError):
    """The program does not open a session whose record is there; safe to show."""

    def __init__(self, program: str) -> None:
        """Name the *program* as users know it."""
        super().__init__(
            f"{program} could not open its session of this chat again, so nothing "
            "was done. Send your message again to go on in a new one, which is told "
            "of the chat so far."
        )


@dataclass(frozen=True)
class SessionBinding:
    """Which session a chat is bound to; without an id, the next turn begins one."""

    id: str = ""
    #: A turn began, and nobody saw its end.
    open: bool = False


def read_binding(
    engine_state: Mapping[str, object], external_session_id: str
) -> SessionBinding:
    """Return the session of the chat with this state and this column.

    LEGACY(engine-session-copies): releases before 1.0 name it in the column. They
    see no session where it is empty and begin a new one, which counts from then on.
    """
    if external_session_id:
        broke_off = bool(engine_state.get("codex_dirty"))
        return SessionBinding(external_session_id, open=broke_off)
    stored = engine_state.get(STATE_KEY)
    if not is_object(stored):
        return SessionBinding(open=bool(engine_state.get("codex_dirty")))
    return SessionBinding(str(stored.get("id") or ""), bool(stored.get("open")))


class EngineSession:
    """The session of one chat during one turn, the same for both programs.

    In order: :meth:`locate`, then :meth:`told` for a turn that has a prompt,
    :meth:`begin` right before the program gets it, and :meth:`settle` once the
    turn's end was seen and the program has ended.
    """

    def __init__(
        self, binding: SessionBinding, publish: BindingCallback | None
    ) -> None:
        """Go on with *binding*; *publish* stores the engine state of the chat."""
        #: The session to go on with, none when a new one begins.
        self.id = binding.id
        #: Nobody saw how the last turn ended.
        self.broke_off = binding.open
        #: Where the program runs.
        self.home = ""
        self._publish = publish
        self._began = SessionBinding()
        self._state: dict[str, Any] = {}

    async def locate(self, files: SessionFiles, *, adopted: bool) -> None:
        """Find where the program goes on, or make room for a new session.

        A turn *adopted* from another worker only goes on in its own session.

        Raises:
            HandoverFailedError: When that session is gone.
        """
        self.home = await files.find(self.id) if self.id else ""
        if self.home:
            return
        if adopted:
            raise HandoverFailedError("its session is gone from the workspace")
        if self.id:
            log.warning("engine_session_gone", session=self.id)
        self.id = ""
        await files.clear()
        self.home = files.first_home

    def told(self, history: Sequence[LLMMessage]) -> list[LLMMessage]:
        """Return what the model hears of the chat before the new message."""
        if not self.id:
            return retell(history, broke_off=self.broke_off)
        return recall(history) if self.broke_off else []

    async def begin(self, session: str, state: Mapping[str, Any]) -> None:
        """Bind the chat to *session*, in which a turn begins now.

        *state* is all else the engine stores with the chat.
        """
        self._began, self._state = SessionBinding(session, open=True), dict(state)
        await self._store(self._began)

    async def settle(self) -> None:
        """Note that the end of the turn that began was seen, if one did.

        Without the note the next turn is told that this one broke off, which
        costs nothing but a look at the workspace.
        """
        if not self._began.open:
            return
        try:
            await self._store(SessionBinding(self._began.id))
        except Exception:
            log.warning("engine_session_not_settled", exc_info=True, secret_safe=True)

    async def withdraw(self, state: Mapping[str, Any]) -> None:
        """Go back to how the chat was: the program did not take the turn."""
        self._began, self._state = SessionBinding(), dict(state)
        await self._store(SessionBinding(self.id, open=self.broke_off))

    async def forget(self, state: Mapping[str, Any]) -> None:
        """Let the next turn begin a new session: the program refuses this one."""
        self.id = ""
        await self.withdraw(state)

    async def _store(self, binding: SessionBinding) -> None:
        if self._publish is not None:
            await self._publish({**self._state, STATE_KEY: asdict(binding)})
