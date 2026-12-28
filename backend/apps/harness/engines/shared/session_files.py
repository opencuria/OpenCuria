"""Where the sessions of Claude Code and Codex lie in the workspace.

Both programs write down a conversation themselves, and that record is the only one:
OpenCuria copies it nowhere and starts the program where the record lies. Each chat
has a folder of its own, named after its id, that goes with the chat.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass

from apps.harness.access.base import WorkspaceAccessor

from .guest_programs import run_guest_program

SESSIONS_ROOT = "/workspace/.opencuria/harness"

#: How many folders of deleted chats one sweep removes; the next one goes on.
_MAX_REMOVED = 100

# Kept standalone so that exactly this program runs, with python3 -I -c.
SESSIONS_PROGRAM = r"""
import json,pathlib,re,shutil,sys
action,root=sys.argv[1],pathlib.Path(sys.argv[2])
assert str(root).endswith('/.opencuria/harness')
FOLDER=re.compile(r'(?:claude|codex)/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
def real(path):
    # A link must not lead out of the folders that OpenCuria manages.
    while path!=root.parents[1]:
        if path.is_symlink(): return False
        path=path.parent
    return True
def folder(name):
    assert FOLDER.fullmatch(name)
    return root/name
def begun(path,marks):
    with open(path,'rb') as lines:
        return any(mark in line for line in lines for mark in marks)
if action=='find':
    chat,wanted=folder(sys.argv[3]),json.loads(sys.argv[4])
    marks=[mark.encode() for mark in wanted['begun']]
    found=[(path.stat().st_mtime,str(home.relative_to(chat)))
           for pattern in wanted['homes'] for home in chat.glob(pattern)
           for path in home.glob(wanted['record'])
           if real(path) and path.is_file() and begun(path,marks)]
    print(max(found)[1] if found else '')
elif action=='list':
    names=(str(path.relative_to(root)) for path in root.glob('*/*'))
    print('\n'.join(name for name in names if FOLDER.fullmatch(name)))
elif action=='remove':
    for path in map(folder,sys.argv[3:]):
        assert real(path.parent)
        if path.is_symlink() or path.is_file(): path.unlink()
        elif path.exists(): shutil.rmtree(path)
else: raise ValueError('Unknown action')
"""


@dataclass(frozen=True)
class RecordLayout:
    """How one program names the records of its sessions."""

    #: The folder below :data:`SESSIONS_ROOT` that holds the chats of the program.
    engine: str
    #: Where a home keeps the record of a session; ``{id}`` stands for its id.
    record: str
    #: What one line of a record holds as soon as a message of the user is in it.
    #: Both programs refuse a record without one or silently begin anew.
    begun: tuple[str, ...]
    #: The homes a chat's folder may have, new sessions begin in the first.
    homes: tuple[str, ...] = ("config",)


class SessionFiles:
    """The folder of one chat: where its program runs and keeps its record."""

    def __init__(
        self, accessor: WorkspaceAccessor, layout: RecordLayout, chat: str
    ) -> None:
        """Address the folder of *chat*, the id of its harness session."""
        self._accessor, self._layout = accessor, layout
        self._name = f"{layout.engine}/{uuid.UUID(str(chat))}"
        self.path = f"{SESSIONS_ROOT}/{self._name}"
        #: Where a new session begins.
        self.first_home = f"{self.path}/{layout.homes[0]}"

    async def find(self, session: str) -> str:
        """Return the home that holds the record of *session*, or nothing."""
        layout = self._layout
        wanted = {
            "homes": layout.homes,
            "record": layout.record.format(id=uuid.UUID(session)),
            "begun": layout.begun,
        }
        home = await _run(self._accessor, "find", self._name, json.dumps(wanted))
        if not home:
            return ""
        if not re.fullmatch(r"[A-Za-z0-9_/-]+", home):
            raise ValueError("Unexpected home of an engine session")
        return f"{self.path}/{home}"

    async def clear(self) -> None:
        """Remove the folder with everything an earlier session left there."""
        await _run(self._accessor, "remove", self._name)


async def remove_orphans(
    accessor: WorkspaceAccessor,
    existing: Callable[[Collection[uuid.UUID]], Awaitable[Collection[uuid.UUID]]],
) -> int:
    """Remove the folders of chats that are gone; return how many went.

    *existing* tells which of some chats the workspace still has.
    """
    names = (await _run(accessor, "list")).split()
    chats = {name: uuid.UUID(name.rpartition("/")[2]) for name in names}
    if not chats:
        return 0
    kept = await existing(set(chats.values()))
    gone = [name for name, chat in chats.items() if chat not in kept][:_MAX_REMOVED]
    if gone:
        await _run(accessor, "remove", *gone)
    return len(gone)


async def _run(accessor: WorkspaceAccessor, action: str, *args: str) -> str:
    return await run_guest_program(
        accessor, SESSIONS_PROGRAM, action, SESSIONS_ROOT, *args
    )
