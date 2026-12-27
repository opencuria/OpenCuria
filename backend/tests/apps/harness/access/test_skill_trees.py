"""Skill folders in a workspace: report digests, then write only changed folders.

``sync_skill_folders`` refuses roots outside ``/workspace/.opencuria/``, asks
the tree program which folders are current (a digest marker per folder),
loads the bytes of the changed folders only and sends them on stdin, never
on argv. The program writes each folder beside its target and swaps it in,
prunes what the mode says (``all``: everything else, ``managed``: marked and
numbered folders plus leftovers, ``""``: nothing) and never follows a symlink.

The first tests script the process stream; the others run the reviewed
program as a local subprocess below a private base (the ``sandbox``
fixture) that stands in for ``/workspace/.opencuria``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest

from apps.harness.access import skill_trees
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.skill_trees import (
    TREE_TIMEOUT,
    Prune,
    SkillFolder,
    SkillRoot,
    SkillTreeError,
    TreeStream,
    current_digests,
    sync_skill_folders,
)
from apps.plugins.services.skill_documents import (
    SkillFileRef,
    SkillPackage,
    render_skill_markdown,
)

MARK = ".opencuria-skill"
RUN = b"#!/bin/sh\necho deployed\n"
GUIDE = b"# Guide\n\nRead me first.\n"
NOTES = b"Release notes template\n"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _ref(path: str, data: bytes, *, executable: bool = False) -> SkillFileRef:
    return SkillFileRef(
        path=path, sha256=_sha(data), size=len(data), executable=executable
    )


def _package(name: str, body: str = "Do it.", *files: SkillFileRef) -> SkillPackage:
    markdown = render_skill_markdown(
        identifier=name, description=f"The {name} skill", body=body
    )
    return SkillPackage(markdown=markdown, files=tuple(files))


DEPLOY = _package(
    "deploy",
    "Run scripts/run.sh.",
    _ref("scripts/run.sh", RUN, executable=True),
    _ref("references/guide.md", GUIDE),
)
NOTES_SKILL = _package("notes", "Fill the template.", _ref("template.md", NOTES))


class Blobs:
    """A blob loader over an in-memory store that records every request."""

    def __init__(self, *items: bytes) -> None:
        self.store = {_sha(item): item for item in items}
        self.requests: list[list[str]] = []

    async def __call__(self, hashes: list[str]) -> dict[str, bytes]:
        self.requests.append(list(hashes))
        return {sha: self.store[sha] for sha in hashes if sha in self.store}


# -- Scripted process streams ---------------------------------------------------


class ScriptedStream:
    """A tree program run that answers with canned stdout and exit code."""

    def __init__(self, output: bytes, exit_code: int | None) -> None:
        self.chunks = [output] if output else []
        self.exit_code = exit_code
        self.sent: list[bytes] = []
        self.eof = False
        self.closed = False

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def send_eof(self) -> None:
        self.eof = True

    async def receive(self) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""

    async def wait_closed(self) -> int | None:
        return self.exit_code

    async def aclose(self) -> None:
        self.closed = True

    def request(self) -> dict[str, Any]:
        """Return the JSON request the caller sent on stdin."""
        return json.loads(b"".join(self.sent))


class ScriptedOpener:
    """Opens scripted runs: ``digests`` prints *digests*, ``sync`` prints nothing."""

    def __init__(
        self,
        digests: bytes = b"{}",
        *,
        exit_codes: dict[str, int | None] | None = None,
    ) -> None:
        self.outputs = {"digests": digests, "sync": b""}
        self.exit_codes: dict[str, int | None] = {
            "digests": 0,
            "sync": 0,
            **(exit_codes or {}),
        }
        self.launches: list[ProcessStreamLaunch] = []
        self.streams: dict[str, ScriptedStream] = {}

    async def open_process(self, launch: ProcessStreamLaunch) -> TreeStream:
        self.launches.append(launch)
        action = launch.command[4]
        stream = ScriptedStream(self.outputs[action], self.exit_codes[action])
        self.streams[action] = stream
        return stream

    @property
    def actions(self) -> list[str]:
        return [launch.command[4] for launch in self.launches]


def _digests(**found: str) -> bytes:
    return json.dumps(found).encode()


@pytest.mark.parametrize(
    "root",
    [
        "/workspace/skills",
        "/workspace/.opencuria",
        "/home/.opencuria/skills",
        "workspace/.opencuria/skills",
        "",
    ],
)
async def test_roots_outside_opencuria_are_refused_before_any_process(
    root: str,
) -> None:
    opener = ScriptedOpener()
    blobs = Blobs(RUN, GUIDE)
    with pytest.raises(SkillTreeError, match="only written below their base"):
        await sync_skill_folders(
            opener,
            SkillRoot(root, prune="all"),
            [SkillFolder("deploy", DEPLOY)],
            load=blobs,
        )
    assert opener.launches == []
    assert blobs.requests == []


async def test_current_folders_are_not_rewritten_and_no_blob_is_loaded() -> None:
    opener = ScriptedOpener(_digests(deploy=DEPLOY.digest, notes=NOTES_SKILL.digest))
    blobs = Blobs(RUN, GUIDE, NOTES)
    written = await sync_skill_folders(
        opener,
        SkillRoot("/workspace/.opencuria/skills", prune="managed"),
        [SkillFolder("deploy", DEPLOY), SkillFolder("notes", NOTES_SKILL)],
        load=blobs,
    )
    assert written == []
    assert opener.actions == ["digests"]
    assert blobs.requests == []
    digests = opener.streams["digests"]
    assert (digests.sent, digests.eof, digests.closed) == ([], True, True)


async def test_only_the_changed_folders_blobs_are_loaded_and_sent() -> None:
    root = "/workspace/.opencuria/claude/skills"
    opener = ScriptedOpener(_digests(notes=NOTES_SKILL.digest, deploy="outdated"))
    blobs = Blobs(RUN, GUIDE, NOTES)
    written = await sync_skill_folders(
        opener,
        SkillRoot(root, prune="managed"),
        [SkillFolder("notes", NOTES_SKILL), SkillFolder("deploy", DEPLOY)],
        load=blobs,
    )
    assert written == ["deploy"]
    assert blobs.requests == [sorted([_sha(RUN), _sha(GUIDE)])]
    assert opener.actions == ["digests", "sync"]
    for launch, action in zip(opener.launches, ["digests", "sync"], strict=True):
        assert launch.command == [
            "python3",
            "-I",
            "-c",
            skill_trees._TREE_PROGRAM,
            action,
            "/workspace/.opencuria",
            root,
        ]
        assert (launch.workdir, launch.timeout) == ("/workspace", TREE_TIMEOUT)
    sync = opener.streams["sync"]
    assert (sync.eof, sync.closed) == (True, True)
    assert sync.request() == {
        "prune": "managed",
        "keep": ["deploy", "notes"],
        "write": [
            {
                "name": "deploy",
                "digest": DEPLOY.digest,
                "files": [
                    {
                        "path": "SKILL.md",
                        "data": _b64(DEPLOY.markdown.encode()),
                        "exec": False,
                    },
                    {"path": "scripts/run.sh", "data": _b64(RUN), "exec": True},
                    {"path": "references/guide.md", "data": _b64(GUIDE), "exec": False},
                ],
            }
        ],
    }


async def test_file_bytes_travel_on_stdin_in_bounded_chunks() -> None:
    large = os.urandom(200 * 1024)
    package = _package("bulk", "Use data.bin.", _ref("assets/data.bin", large))
    opener = ScriptedOpener()
    await sync_skill_folders(
        opener,
        SkillRoot("/workspace/.opencuria/skills", prune=""),
        [SkillFolder("bulk", package)],
        load=Blobs(large),
    )
    sync = opener.streams["sync"]
    assert len(sync.sent) > 1
    assert all(len(chunk) <= 64 * 1024 for chunk in sync.sent)
    assert sync.request()["write"][0]["files"][1]["data"] == _b64(large)
    assert opener.launches[1].command[4:] == [
        "sync",
        "/workspace/.opencuria",
        "/workspace/.opencuria/skills",
    ]


async def test_a_missing_blob_fails_before_anything_is_written() -> None:
    opener = ScriptedOpener()
    with pytest.raises(SkillTreeError, match=r"scripts/run\.sh is no longer stored"):
        await sync_skill_folders(
            opener,
            SkillRoot("/workspace/.opencuria/skills", prune="managed"),
            [SkillFolder("deploy", DEPLOY)],
            load=Blobs(GUIDE),
        )
    assert opener.actions == ["digests"]


@pytest.mark.parametrize("exit_code", [1, 2, None])
async def test_a_failing_write_raises_and_closes_the_stream(
    exit_code: int | None,
) -> None:
    opener = ScriptedOpener(exit_codes={"sync": exit_code})
    with pytest.raises(SkillTreeError, match="Writing skill folders"):
        await sync_skill_folders(
            opener,
            SkillRoot("/workspace/.opencuria/skills", prune=""),
            [SkillFolder("deploy", DEPLOY)],
            load=Blobs(RUN, GUIDE),
        )
    assert opener.actions == ["digests", "sync"]
    assert opener.streams["sync"].closed


async def test_a_payload_over_the_limit_is_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(skill_trees, "MAX_TREE_PAYLOAD", 64)
    opener = ScriptedOpener()
    with pytest.raises(SkillTreeError, match="too large"):
        await sync_skill_folders(
            opener,
            SkillRoot("/workspace/.opencuria/skills", prune=""),
            [SkillFolder("deploy", DEPLOY)],
            load=Blobs(RUN, GUIDE),
        )
    assert opener.actions == ["digests"]


@pytest.mark.parametrize(
    ("output", "exit_code", "expected"),
    [
        (b'{"deploy": "abc"}', 0, {"deploy": "abc"}),
        (b'{"deploy": 7}', 0, {"deploy": "7"}),
        (b'{"deploy": "abc"}', 1, {}),
        (b'{"deploy": "abc"}', None, {}),
        (b"", 0, {}),
        (b"not json", 0, {}),
        (b"\xff\xfe\x00garbage", 0, {}),
        (b'["deploy"]', 0, {}),
        (b'"deploy"', 0, {}),
        (b"null", 0, {}),
        (b'{"deploy": "abc"', 0, {}),
    ],
)
async def test_current_digests_tolerates_garbage(
    output: bytes, exit_code: int | None, expected: dict[str, str]
) -> None:
    opener = ScriptedOpener(output, exit_codes={"digests": exit_code})
    assert await current_digests(opener, "/workspace/.opencuria/skills") == expected
    assert opener.launches[0].command[4:] == [
        "digests",
        "/workspace/.opencuria",
        "/workspace/.opencuria/skills",
    ]


@pytest.mark.parametrize(
    ("found", "prune", "syncs"),
    [
        ({}, "all", False),
        ({"gone": "abc"}, "", False),
        ({"gone": "abc"}, "managed", True),
        ({"gone": "abc"}, "all", True),
        # LEGACY(unmarked-skill-folders): only its number tells whose it is.
        ({"opencuria-skill-004": ""}, "managed", True),
        ({"opencuria-skill-04": ""}, "managed", False),
        ({"mine": ""}, "managed", False),
        ({"mine": ""}, "all", True),
    ],
)
async def test_stale_entries_trigger_a_sync_only_as_the_prune_mode_says(
    found: dict[str, str], prune: Prune, syncs: bool
) -> None:
    opener = ScriptedOpener(_digests(deploy=DEPLOY.digest, **found))
    written = await sync_skill_folders(
        opener,
        SkillRoot("/workspace/.opencuria/skills", prune=prune),
        [SkillFolder("deploy", DEPLOY)],
        load=Blobs(),
    )
    assert written == []
    assert opener.actions == (["digests", "sync"] if syncs else ["digests"])
    if syncs:
        assert opener.streams["sync"].request() == {
            "prune": prune,
            "keep": ["deploy"],
            "write": [],
        }


# -- The reviewed program, run locally --------------------------------------------


class LocalStream:
    """The tree program as a local subprocess behind the stream contract."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        self.process = process
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.stderr = asyncio.create_task(process.stderr.read())

    async def send(self, data: bytes) -> None:
        # A program that refused its arguments exits without reading stdin.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.stdin.write(data)
            await self.stdin.drain()

    async def send_eof(self) -> None:
        self.stdin.close()

    async def receive(self) -> bytes:
        return await self.stdout.read(65536)

    async def wait_closed(self) -> int | None:
        return await self.process.wait()

    async def aclose(self) -> None:
        if not self.stdin.is_closing():
            self.stdin.close()
        await self.process.wait()
        await self.stderr


class LocalOpener:
    """Runs every launch as a local subprocess and records it."""

    def __init__(self) -> None:
        self.launches: list[ProcessStreamLaunch] = []
        self.streams: list[LocalStream] = []

    async def open_process(self, launch: ProcessStreamLaunch) -> TreeStream:
        assert launch.command[:4] == [
            "python3",
            "-I",
            "-c",
            skill_trees._TREE_PROGRAM,
        ]
        self.launches.append(launch)
        process = await asyncio.create_subprocess_exec(
            *launch.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stream = LocalStream(process)
        self.streams.append(stream)
        return stream

    @property
    def actions(self) -> list[str]:
        return [launch.command[4] for launch in self.launches]

    def errors(self) -> list[bytes]:
        """Return the stderr of every finished run."""
        return [stream.stderr.result() for stream in self.streams]


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    """A private base standing in for /workspace/.opencuria."""
    base = tmp_path / "opencuria"
    base.mkdir()
    return base


@pytest.fixture
def umask() -> int:
    """The process umask the program's file modes are subject to."""
    current = os.umask(0o022)
    os.umask(current)
    return current


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _tree(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))


async def _sync(
    sandbox: Path,
    opener: LocalOpener,
    root: Path,
    folders: dict[str, SkillPackage],
    *,
    blobs: Blobs | None = None,
    prune: Prune = "managed",
) -> list[str]:
    return await sync_skill_folders(
        opener,
        SkillRoot(str(root), prune=prune, base=f"{sandbox}/"),
        [SkillFolder(name, package) for name, package in folders.items()],
        load=blobs or Blobs(RUN, GUIDE, NOTES),
    )


async def _current(
    sandbox: Path, opener: LocalOpener, root: Path | str
) -> dict[str, str]:
    return await current_digests(opener, str(root), base=f"{sandbox}/")


async def test_first_sync_writes_skill_md_files_modes_and_marker(
    sandbox: Path, umask: int
) -> None:
    opener = LocalOpener()
    blobs = Blobs(RUN, GUIDE)
    root = sandbox / "skills"
    assert await _sync(sandbox, opener, root, {"deploy": DEPLOY}, blobs=blobs) == [
        "deploy"
    ]
    folder = root / "deploy"
    assert os.listdir(root) == ["deploy"]
    assert _tree(folder) == [
        MARK,
        "SKILL.md",
        "references",
        "references/guide.md",
        "scripts",
        "scripts/run.sh",
    ]
    assert (folder / "SKILL.md").read_text() == DEPLOY.markdown
    assert (folder / "scripts/run.sh").read_bytes() == RUN
    assert (folder / "references/guide.md").read_bytes() == GUIDE
    assert (folder / MARK).read_text() == DEPLOY.digest
    assert _mode(folder / "scripts/run.sh") == 0o755 & ~umask
    assert _mode(folder / "references/guide.md") == 0o644 & ~umask
    assert _mode(folder / "SKILL.md") == 0o644 & ~umask
    assert _mode(folder / MARK) == 0o644 & ~umask
    assert blobs.requests == [sorted([_sha(RUN), _sha(GUIDE)])]
    assert opener.actions == ["digests", "sync"]
    assert await _current(sandbox, opener, root) == {"deploy": DEPLOY.digest}


async def test_a_second_sync_of_the_same_folders_writes_nothing(sandbox: Path) -> None:
    opener = LocalOpener()
    root = sandbox / "skills"
    folders = {"deploy": DEPLOY, "notes": NOTES_SKILL}
    assert await _sync(sandbox, opener, root, folders) == ["deploy", "notes"]
    inodes = {name: (root / name).stat().st_ino for name in folders}
    blobs = Blobs(RUN, GUIDE, NOTES)
    assert await _sync(sandbox, opener, root, folders, blobs=blobs, prune="all") == []
    assert opener.actions == ["digests", "sync", "digests"]
    assert blobs.requests == []
    assert {name: (root / name).stat().st_ino for name in folders} == inodes


async def test_a_changed_folder_is_swapped_in_and_the_others_stay(
    sandbox: Path,
) -> None:
    opener = LocalOpener()
    root = sandbox / "skills"
    assert await _sync(sandbox, opener, root, {"deploy": DEPLOY, "notes": NOTES_SKILL})
    notes_inode = (root / "notes").stat().st_ino
    changed = _package(
        "deploy",
        "Run scripts/run.sh twice.",
        _ref("scripts/run.sh", RUN, executable=True),
    )
    blobs = Blobs(RUN, GUIDE, NOTES)
    written = await _sync(
        sandbox, opener, root, {"deploy": changed, "notes": NOTES_SKILL}, blobs=blobs
    )
    assert written == ["deploy"]
    assert blobs.requests == [[_sha(RUN)]]
    assert sorted(os.listdir(root)) == ["deploy", "notes"]
    assert _tree(root / "deploy") == [MARK, "SKILL.md", "scripts", "scripts/run.sh"]
    assert (root / "deploy/SKILL.md").read_text() == changed.markdown
    assert (root / "notes").stat().st_ino == notes_inode
    assert await _current(sandbox, opener, root) == {
        "deploy": changed.digest,
        "notes": NOTES_SKILL.digest,
    }


@pytest.mark.parametrize(
    ("prune", "remaining"),
    [
        ("all", ["deploy"]),
        ("managed", ["deploy", "mine", "notes.txt", "planted"]),
        (
            "",
            [
                ".old-1234",
                ".tmp-5678",
                "deploy",
                "mine",
                "notes",
                "notes.txt",
                "opencuria-skill-007",
                "planted",
            ],
        ),
    ],
)
async def test_prune_modes_remove_what_they_name(
    sandbox: Path, prune: Prune, remaining: list[str]
) -> None:
    opener = LocalOpener()
    root = sandbox / "skills"
    await _sync(
        sandbox, opener, root, {"deploy": DEPLOY, "notes": NOTES_SKILL}, prune=""
    )
    (root / "mine").mkdir()
    (root / "mine/own.md").write_text("mine")
    (root / "notes.txt").write_text("foreign file")
    # LEGACY(unmarked-skill-folders): only its number tells whose it is.
    (root / "opencuria-skill-007").mkdir()
    (root / "opencuria-skill-007/SKILL.md").write_text("numbered")
    (root / ".tmp-5678").mkdir()
    (root / ".old-1234").mkdir()
    # A marker that is a symlink does not make a folder managed.
    (sandbox / "digest.txt").write_text(NOTES_SKILL.digest)
    (root / "planted").mkdir()
    (root / "planted" / MARK).symlink_to(sandbox / "digest.txt")
    changed = _package(
        "deploy", "Changed.", _ref("scripts/run.sh", RUN, executable=True)
    )
    assert await _sync(sandbox, opener, root, {"deploy": changed}, prune=prune) == [
        "deploy"
    ]
    assert sorted(os.listdir(root)) == remaining
    assert (root / "deploy/SKILL.md").read_text() == changed.markdown
    assert (sandbox / "digest.txt").read_text() == NOTES_SKILL.digest
    if "mine" in remaining:
        assert (root / "mine/own.md").read_text() == "mine"


async def test_a_stale_managed_folder_alone_is_pruned(sandbox: Path) -> None:
    opener = LocalOpener()
    root = sandbox / "skills"
    await _sync(sandbox, opener, root, {"deploy": DEPLOY, "notes": NOTES_SKILL})
    blobs = Blobs(RUN, GUIDE, NOTES)
    assert await _sync(sandbox, opener, root, {"deploy": DEPLOY}, blobs=blobs) == []
    assert os.listdir(root) == ["deploy"]
    assert opener.actions[-2:] == ["digests", "sync"]
    assert all(not request for request in blobs.requests)


async def test_digests_of_a_missing_root_are_empty_and_create_nothing(
    sandbox: Path,
) -> None:
    opener = LocalOpener()
    root = sandbox / "absent" / "skills"
    assert await _current(sandbox, opener, root) == {}
    assert not (sandbox / "absent").exists()
    assert opener.errors() == [b""]


async def test_digests_list_only_skill_names(sandbox: Path) -> None:
    opener = LocalOpener()
    root = sandbox / "skills"
    await _sync(sandbox, opener, root, {"deploy": DEPLOY})
    (root / "Upper").mkdir()
    (root / "file-entry").write_text("not a folder")
    (root / ".hidden").mkdir()
    (root / "bare").mkdir()
    assert await _current(sandbox, opener, root) == {
        "deploy": DEPLOY.digest,
        "file-entry": "",
        "bare": "",
    }


@pytest.mark.parametrize("root", ["link", "via/skills"])
async def test_a_symlinked_root_is_refused(sandbox: Path, root: str) -> None:
    target = sandbox / "target"
    target.mkdir()
    (sandbox / "link").symlink_to(target, target_is_directory=True)
    (sandbox / "via").symlink_to(target, target_is_directory=True)
    opener = LocalOpener()
    with pytest.raises(SkillTreeError, match="Writing skill folders"):
        await _sync(sandbox, opener, sandbox / root, {"deploy": DEPLOY})
    assert opener.actions == ["digests", "sync"]
    assert os.listdir(target) == []
    assert all(error for error in opener.errors())


async def test_symlinks_in_the_root_are_replaced_or_removed_not_followed(
    sandbox: Path,
) -> None:
    outside = sandbox / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    root = sandbox / "skills"
    root.mkdir()
    (root / "deploy").symlink_to(outside, target_is_directory=True)
    (root / "stray").symlink_to(outside, target_is_directory=True)
    opener = LocalOpener()
    assert await _current(sandbox, opener, root) == {"deploy": "", "stray": ""}
    assert await _sync(sandbox, opener, root, {"deploy": DEPLOY}, prune="all") == [
        "deploy"
    ]
    assert os.listdir(root) == ["deploy"]
    assert not (root / "deploy").is_symlink()
    assert (root / "deploy/SKILL.md").read_text() == DEPLOY.markdown
    assert os.listdir(outside) == ["keep.txt"]
    assert (outside / "keep.txt").read_text() == "keep"


async def test_a_root_escaping_through_dotdot_is_refused_by_the_program(
    sandbox: Path,
) -> None:
    # A plain prefix check would pass; the caller refuses ``..`` before any
    # process, and the program itself normalizes and refuses as well.
    name = f"escape-{uuid.uuid4().hex}"
    root = f"{sandbox}/../../{name}"
    assert root.startswith(f"{sandbox}/")
    workspace = sandbox.parent.parent
    opener = LocalOpener()
    with pytest.raises(SkillTreeError, match="only written below their base"):
        await sync_skill_folders(
            opener,
            SkillRoot(root, prune="", base=f"{sandbox}/"),
            [SkillFolder("deploy", DEPLOY)],
            load=Blobs(RUN, GUIDE),
        )
    assert opener.actions == []
    assert await _current(sandbox, opener, root) == {}
    assert opener.actions == ["digests"]
    assert name not in os.listdir(workspace)
    assert all(b"AssertionError" in error for error in opener.errors())
