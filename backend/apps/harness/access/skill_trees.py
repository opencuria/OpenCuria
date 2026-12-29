"""Write skill folders into a workspace: SKILL.md plus supporting files.

All three engines read skills as folders (Agent Skills standard): Claude
and Codex from their managed skill directories, the native engine from
``/workspace/.opencuria/skills``. One bounded, symlink-refusing Python
program in the workspace first reports which folders are current (a digest
marker per folder), then writes only the changed ones. File bytes travel on
stdin, never on argv, and are loaded only for folders that changed.

Folders are written beside their target and swapped in, so an agent never
sees a half-written skill.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from apps.plugins.services.skill_documents import SKILL_FILE, SkillPackage

from .process_launch import ProcessStreamLaunch

#: Skill folders are only written below this directory.
SKILL_TREE_ROOT = "/workspace/.opencuria/"
#: Where the native engine's skill tool writes the folders it loads.
NATIVE_SKILLS_ROOT = "/workspace/.opencuria/skills"
#: LEGACY(unmarked-skill-folders): folders earlier releases wrote for Codex, pruned
#: like marked ones.
_UNMARKED = re.compile(r"^opencuria-skill-\d{3}$")
MAX_TREE_PAYLOAD = 96 * 1024 * 1024
TREE_TIMEOUT = 120.0

#: Load file bytes by content hash.
BlobLoader = Callable[[list[str]], Awaitable[dict[str, bytes]]]
#: What else a sync removes from a root (see :func:`sync_skill_folders`).
Prune = Literal["all", "managed", ""]


class SkillTreeError(RuntimeError):
    """A skill folder could not be written (messages omit remote output)."""


class TreeStream(Protocol):
    """The byte stream of the tree program."""

    async def send(self, data: bytes) -> None:
        """Write to the program's stdin."""
        ...

    async def send_eof(self) -> None:
        """Close the program's stdin."""
        ...

    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks EOF."""
        ...

    async def wait_closed(self) -> int | None:
        """Wait for the program to exit; return its exit code if known."""
        ...

    async def aclose(self) -> None:
        """Close the stream."""
        ...


class TreeOpener(Protocol):
    """A workspace accessor able to open process streams."""

    def open_process(self, launch: ProcessStreamLaunch) -> Awaitable[TreeStream]:
        """Open a process stream in the workspace."""
        ...


@dataclass(frozen=True)
class SkillRoot:
    """Where skill folders go and what else a sync may remove there.

    ``prune``: ``all`` removes everything else (a root the engine owns
    alone), ``managed`` only folders OpenCuria wrote, ``""`` nothing. The
    program never leaves ``base``.
    """

    path: str
    prune: Prune = ""
    base: str = SKILL_TREE_ROOT


@dataclass(frozen=True)
class SkillFolder:
    """A folder to keep in a skill root: its directory name and content."""

    name: str
    package: SkillPackage


# Kept standalone so the exact reviewed program runs with python3 -I -c.
_TREE_PROGRAM = r"""
import base64, json, os, re, stat, sys, uuid
action, base = sys.argv[1], os.path.normpath(sys.argv[2])
root = os.path.normpath(sys.argv[3])
assert os.path.commonpath((base, root)) == base and root != base
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
MARK = '.opencuria-skill'
FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
def enter(parent, name, create):
    try:
        return os.open(name, FLAGS, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(name, 0o755, dir_fd=parent)
        except FileExistsError:
            pass
        return os.open(name, FLAGS, dir_fd=parent)
def walk(path, create):
    fd = os.open('/', FLAGS)
    for part in path.strip('/').split('/'):
        child = enter(fd, part, create)
        os.close(fd)
        fd = child
    return fd
def remove(parent, name):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent)
        return
    fd = os.open(name, FLAGS, dir_fd=parent)
    try:
        for entry in os.listdir(fd):
            remove(fd, entry)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)
def digest_of(fd, name):
    try:
        sub = os.open(name, FLAGS, dir_fd=fd)
    except OSError:
        return ''
    try:
        mfd = os.open(MARK, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0), dir_fd=sub)
        with os.fdopen(mfd, 'rb') as handle:
            return handle.read(128).decode().strip()
    except OSError:
        return ''
    finally:
        os.close(sub)
def write(fd, rel, data, mode):
    parts = rel.split('/')
    assert parts and all(p and p not in ('.', '..') for p in parts)
    cur = fd
    opened = []
    try:
        for part in parts[:-1]:
            cur = enter(cur, part, True)
            opened.append(cur)
        out = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL
                      | getattr(os, 'O_NOFOLLOW', 0), mode, dir_fd=cur)
        with os.fdopen(out, 'wb') as handle:
            handle.write(data)
    finally:
        for item in reversed(opened):
            os.close(item)
try:
    fd = walk(root, action == 'sync')
except FileNotFoundError:
    print('{}')
    raise SystemExit(0)
try:
    if action == 'digests':
        found = {n: digest_of(fd, n) for n in os.listdir(fd) if NAME.match(n)}
        print(json.dumps(found))
    elif action == 'sync':
        request = json.loads(sys.stdin.buffer.read())
        keep = set(request['keep'])
        prune = request['prune']
        # LEGACY(unmarked-skill-folders)
        unmarked = re.compile(r'^opencuria-skill-\d{3}$')
        for entry in os.listdir(fd) if prune else []:
            if entry in keep:
                continue
            managed = bool(digest_of(fd, entry)) or bool(unmarked.match(entry))
            if prune == 'all' or managed or entry.startswith(('.tmp-', '.old-')):
                remove(fd, entry)
        for folder in request['write']:
            name = folder['name']
            assert NAME.match(name)
            temp = '.tmp-' + uuid.uuid4().hex
            os.mkdir(temp, 0o755, dir_fd=fd)
            tfd = os.open(temp, FLAGS, dir_fd=fd)
            try:
                for item in folder['files']:
                    data = base64.b64decode(item['data'])
                    write(tfd, item['path'], data, 0o755 if item['exec'] else 0o644)
                write(tfd, MARK, folder['digest'].encode(), 0o644)
            finally:
                os.close(tfd)
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                old = '.old-' + uuid.uuid4().hex
                os.rename(name, old, src_dir_fd=fd, dst_dir_fd=fd)
                os.rename(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
                remove(fd, old)
            except FileNotFoundError:
                os.rename(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    else:
        raise SystemExit(2)
finally:
    os.close(fd)
"""


async def _run(opener: TreeOpener, args: list[str], payload: bytes = b"") -> bytes:
    """Run the tree program; return its stdout or raise SkillTreeError."""
    stream = await opener.open_process(
        ProcessStreamLaunch(
            ["python3", "-I", "-c", _TREE_PROGRAM, *args],
            workdir="/workspace",
            timeout=TREE_TIMEOUT,
        )
    )
    output = bytearray()
    try:
        for offset in range(0, len(payload), 64 * 1024):
            await stream.send(payload[offset : offset + 64 * 1024])
        await stream.send_eof()
        while chunk := await stream.receive():
            if len(output) < 1024 * 1024:
                output.extend(chunk)
        exit_code = await stream.wait_closed()
    finally:
        await stream.aclose()
    if exit_code != 0:
        raise SkillTreeError("Writing skill folders in the workspace failed")
    return bytes(output)


async def current_digests(
    opener: TreeOpener, root: str, *, base: str = SKILL_TREE_ROOT
) -> dict[str, str]:
    """Return the digest of every skill folder in *root* (none if it is missing)."""
    try:
        raw = await _run(opener, ["digests", base.rstrip("/"), root])
        found = json.loads(raw or b"{}")
    except (SkillTreeError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {str(name): str(digest) for name, digest in found.items()}


def _files(package: SkillPackage, blobs: dict[str, bytes]) -> list[dict[str, object]]:
    files: list[dict[str, object]] = [
        {
            "path": SKILL_FILE,
            "data": base64.b64encode(package.markdown.encode()).decode(),
            "exec": False,
        }
    ]
    for ref in package.files:
        data = blobs.get(ref.sha256)
        if data is None:
            raise SkillTreeError(f"Skill file {ref.path} is no longer stored")
        files.append(
            {
                "path": ref.path,
                "data": base64.b64encode(data).decode(),
                "exec": ref.executable,
            }
        )
    return files


async def sync_skill_folders(
    opener: TreeOpener,
    target: SkillRoot,
    folders: Sequence[SkillFolder],
    *,
    load: BlobLoader,
) -> list[str]:
    """Make *target* hold *folders*; return the names that were (re)written.

    Folders whose digest marker matches are left alone; others are written
    and, as ``target.prune`` says, the rest removed.

    Raises:
        SkillTreeError: When the folders cannot be written.
    """
    root, prune, base = target.path, target.prune, target.base
    prefix = base.rstrip("/") + "/"
    if not root.startswith(prefix) or ".." in root.split("/"):
        raise SkillTreeError("Skill folders are only written below their base")
    current = await current_digests(opener, root, base=base)
    names = {folder.name for folder in folders}
    changed = [
        folder
        for folder in folders
        if current.get(folder.name) != folder.package.digest
    ]
    stale = bool(prune) and any(
        name not in names
        and (prune == "all" or digest or _UNMARKED.match(name) is not None)
        for name, digest in current.items()
    )
    if not changed and not stale:
        return []
    blobs = await load(
        sorted({ref.sha256 for folder in changed for ref in folder.package.files})
    )
    request = {
        "prune": prune,
        "keep": sorted(names),
        "write": [
            {
                "name": folder.name,
                "digest": folder.package.digest,
                "files": _files(folder.package, blobs),
            }
            for folder in changed
        ],
    }
    payload = json.dumps(request, separators=(",", ":")).encode()
    if len(payload) > MAX_TREE_PAYLOAD:
        raise SkillTreeError("The skill folders are too large to write")
    await _run(opener, ["sync", base.rstrip("/"), root], payload)
    return [folder.name for folder in changed]
