"""Skill folders of the native engine: written when a skill is used.

The skill tool syncs the folder of a skill with supporting files to
``/workspace/.opencuria/skills/<name>`` (pruning nothing else there) and
names that path and the files in its output; a skill without files opens
no process and a folder that cannot be written fails the call.
``deliver_message_skills`` writes the folders of the skills selected for a
message and still returns their instructions when that fails.
``load_skill_blobs`` reads stored file bytes by content hash.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from typing import Any

import pytest
from django.db import OperationalError
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.skill_trees import NATIVE_SKILLS_ROOT
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.skill import (
    SkillCatalog,
    SkillTool,
    deliver_message_skills,
    load_skill_blobs,
    write_native_folder,
)
from apps.plugins.services.runtime_snapshot import SkillEntry
from apps.plugins.services.skill_documents import (
    SkillFileRef,
    SkillPackage,
)
from apps.plugins.services.skill_store import SkillStoreService
from apps.plugins.services.skills import PluginSkillService
from common.database_outages import outlast_outage
from tests.apps.harness.support.fakes import FakeAccessor

SCRIPT = b"#!/bin/sh\nmake deploy\n"
FOLDER = "/workspace/.opencuria/skills/deploy"


def _ref(path: str, data: bytes, *, executable: bool = False) -> SkillFileRef:
    return SkillFileRef(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        executable=executable,
    )


def _entry(*files: SkillFileRef) -> SkillEntry:
    return SkillEntry(
        identifier="deploy",
        name="Deploy",
        plugin_name="Ops",
        description="Deploy the app",
        body="\nRun scripts/deploy.sh.\n",
        files=files,
    )


class Blobs:
    """A blob loader over an in-memory store that records every request."""

    def __init__(self, *items: bytes) -> None:
        self.store = {hashlib.sha256(item).hexdigest(): item for item in items}
        self.requests: list[list[str]] = []

    async def __call__(self, hashes: list[str]) -> dict[str, bytes]:
        self.requests.append(list(hashes))
        return {sha: self.store[sha] for sha in hashes if sha in self.store}


class ProgramStream(WorkspaceByteStream):
    """One run of the tree program, emulated by :class:`FolderAccessor`."""

    def __init__(self, accessor: FolderAccessor, action: str, root: str) -> None:
        super().__init__(accessor.workspace_id, uuid.uuid4().hex)
        self.accessor = accessor
        self.action = action
        self.root = root
        self.output = json.dumps(accessor.digests).encode()
        self.sent = bytearray()

    @override
    async def send(self, data: bytes) -> None:
        self.sent.extend(data)

    @override
    async def send_eof(self) -> None:
        return

    @override
    async def receive(self) -> bytes:
        if self.action != "digests":
            return b""
        output, self.output = self.output, b""
        return output

    @override
    async def wait_closed(self) -> int | None:
        if self.action == "sync":
            self.accessor.apply(self.root, json.loads(bytes(self.sent)))
        return self.accessor.exit_code

    @override
    async def aclose(self) -> None:
        return


class FolderAccessor(FakeAccessor):
    """A workspace whose process streams run the tree program in memory."""

    def __init__(self, *, exit_code: int = 0) -> None:
        super().__init__("ws-skills")
        self.exit_code = exit_code
        self.launches: list[ProcessStreamLaunch] = []
        self.requests: list[dict[str, Any]] = []
        self.digests: dict[str, str] = {}
        self.folders: dict[str, dict[str, tuple[bytes, bool]]] = {}

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        self.launches.append(launch)
        # python3 -I -c PROGRAM <action> <base> <root>
        return ProgramStream(self, launch.command[4], launch.command[6])

    def apply(self, root: str, request: dict[str, Any]) -> None:
        """Record a sync request and, when it succeeds, its folders."""
        self.requests.append(request)
        if self.exit_code:
            return
        for folder in request["write"]:
            self.folders[f"{root}/{folder['name']}"] = {
                item["path"]: (base64.b64decode(item["data"]), item["exec"])
                for item in folder["files"]
            }
            self.digests[folder["name"]] = folder["digest"]

    @property
    def actions(self) -> list[list[str]]:
        return [[launch.command[4], launch.command[6]] for launch in self.launches]


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="s", workspace_id="w", accessor=accessor)


async def test_a_skill_with_files_is_written_and_its_path_named() -> None:
    entry = _entry(_ref("scripts/deploy.sh", SCRIPT, executable=True))
    accessor = FolderAccessor()
    accessor.digests["other"] = "written-earlier"
    blobs = Blobs(SCRIPT)
    result = await SkillTool(SkillCatalog([entry]), load=blobs).execute(
        {"name": "Deploy"}, _ctx(accessor)
    )
    assert NATIVE_SKILLS_ROOT == "/workspace/.opencuria/skills"
    assert result.output == (
        f'<skill name="deploy" plugin="Ops" path="{FOLDER}">\n'
        "Run scripts/deploy.sh.\n</skill>\n"
        f"Files: scripts/deploy.sh (relative to {FOLDER})"
    )
    assert result.metadata == {"skill": "deploy", "plugin": "Ops", "path": FOLDER}
    assert accessor.actions == [
        ["digests", NATIVE_SKILLS_ROOT],
        ["sync", NATIVE_SKILLS_ROOT],
    ]
    assert accessor.folders == {
        FOLDER: {
            "SKILL.md": (entry.markdown().encode(), False),
            "scripts/deploy.sh": (SCRIPT, True),
        }
    }
    assert accessor.requests[0]["prune"] == ""
    assert accessor.requests[0]["keep"] == ["deploy"]
    assert blobs.requests == [[hashlib.sha256(SCRIPT).hexdigest()]]


async def test_loading_a_skill_again_rewrites_nothing() -> None:
    entry = _entry(_ref("scripts/deploy.sh", SCRIPT, executable=True))
    accessor = FolderAccessor()
    blobs = Blobs(SCRIPT)
    tool = SkillTool(SkillCatalog([entry]), load=blobs)
    first = await tool.execute({"name": "deploy"}, _ctx(accessor))
    second = await tool.execute({"name": "deploy"}, _ctx(accessor))
    assert second.output == first.output
    assert [action[0] for action in accessor.actions] == ["digests", "sync", "digests"]
    assert len(blobs.requests) == 1


async def test_a_skill_without_files_writes_no_folder() -> None:
    accessor = FolderAccessor()
    blobs = Blobs()
    result = await SkillTool(SkillCatalog([_entry()]), load=blobs).execute(
        {"name": "deploy"}, _ctx(accessor)
    )
    assert result.output == (
        '<skill name="deploy" plugin="Ops">\nRun scripts/deploy.sh.\n</skill>'
    )
    assert result.metadata == {"skill": "deploy", "plugin": "Ops"}
    assert accessor.launches == []
    assert blobs.requests == []


@pytest.mark.parametrize(
    ("stored", "exit_code", "reason"),
    [
        ((), 0, "Skill file scripts/deploy.sh is no longer stored"),
        ((SCRIPT,), 1, "Writing skill folders in the workspace failed"),
    ],
)
async def test_a_folder_that_cannot_be_written_fails_the_call(
    stored: tuple[bytes, ...], exit_code: int, reason: str
) -> None:
    entry = _entry(_ref("scripts/deploy.sh", SCRIPT, executable=True))
    accessor = FolderAccessor(exit_code=exit_code)
    tool = SkillTool(SkillCatalog([entry]), load=Blobs(*stored))
    message = f"Skill 'deploy' could not be written to the workspace: {reason}"
    with pytest.raises(ToolError) as caught:
        await tool.execute({"name": "deploy"}, _ctx(accessor))
    assert str(caught.value) == message
    assert accessor.folders == {}


async def test_long_file_lists_are_cut_after_forty_paths() -> None:
    contents = [f"file {index}\n".encode() for index in range(41)]
    refs = [_ref(f"refs/f{index:02}.md", data) for index, data in enumerate(contents)]
    accessor = FolderAccessor()
    result = await SkillTool(
        SkillCatalog([_entry(*refs)]), load=Blobs(*contents)
    ).execute({"name": "deploy"}, _ctx(accessor))
    listed = ", ".join(f"refs/f{index:02}.md" for index in range(40))
    assert result.output.endswith(f"\nFiles: {listed} … (relative to {FOLDER})")
    assert len(accessor.folders[FOLDER]) == 42


async def test_write_native_folder_returns_the_folder_path() -> None:
    accessor = FolderAccessor()
    package = SkillPackage(markdown="Body\n", files=(_ref("a.txt", b"a"),))
    path = await write_native_folder(accessor, "notes", package, load=Blobs(b"a"))
    assert path == "/workspace/.opencuria/skills/notes"
    assert accessor.folders[path] == {
        "SKILL.md": (b"Body\n", False),
        "a.txt": (b"a", False),
    }


RELEASE = (
    "---\nname: Release Notes\ndescription: Write notes\n---\n\nUse template.md.\n"
)


async def test_the_folders_of_a_messages_skills_are_written_before_it() -> None:
    accessor = FolderAccessor()
    accessor.digests["other"] = "written-earlier"
    skills = MessageSkills(
        ("s1", "s2"),
        (
            SkillPackage(markdown=RELEASE, files=(_ref("template.md", b"t"),)),
            SkillPackage(markdown="---\nname: Plain\n---\nBe terse."),
        ),
    )

    text = await deliver_message_skills(accessor, skills, load=Blobs(b"t"))

    folder = "/workspace/.opencuria/skills/release-notes"
    assert text == skills.context
    assert f'path="{folder}"' in text
    # Only skills with files need a folder; folders of other skills stay.
    assert set(accessor.folders) == {folder}
    assert accessor.requests[0]["prune"] == ""


async def test_messages_without_skill_files_open_no_process() -> None:
    accessor = FolderAccessor()
    plain = MessageSkills(("s1",), (SkillPackage(markdown=RELEASE),))

    assert await deliver_message_skills(accessor, plain, load=Blobs()) == plain.context
    assert await deliver_message_skills(accessor, NO_MESSAGE_SKILLS, load=Blobs()) == ""
    assert accessor.launches == []


@pytest.mark.parametrize("failure", ["program", "runner"])
async def test_a_messages_skill_whose_folder_fails_keeps_its_instructions(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    accessor = FolderAccessor(exit_code=1)
    if failure == "runner":

        async def offline(launch: ProcessStreamLaunch) -> WorkspaceByteStream:
            raise ConnectionError("runner offline")

        monkeypatch.setattr(accessor, "open_process", offline)
    skills = MessageSkills(
        ("s1",), (SkillPackage(markdown=RELEASE, files=(_ref("t.md", b"t"),)),)
    )

    text = await deliver_message_skills(accessor, skills, load=Blobs(b"t"))

    assert "Use template.md." in text
    assert accessor.folders == {}


@pytest.mark.django_db(transaction=True)
async def test_load_skill_blobs_reads_stored_bytes_by_hash() -> None:
    data = b"#!/bin/sh\necho stored\n"
    stored = SkillStoreService().upload(base64.b64encode(data).decode())
    other = SkillStoreService().upload(base64.b64encode(b"other").decode())
    missing = hashlib.sha256(b"never stored").hexdigest()
    assert await load_skill_blobs([stored["sha256"], missing]) == {
        stored["sha256"]: data
    }
    assert await load_skill_blobs([other["sha256"], stored["sha256"]]) == {
        other["sha256"]: b"other",
        stored["sha256"]: data,
    }
    assert await load_skill_blobs([]) == {}


async def test_a_messages_skill_waits_for_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = {hashlib.sha256(b"t").hexdigest(): b"t"}
    answers = [OperationalError("the database is starting up"), files]

    def read(_hashes: object) -> dict[str, bytes]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    monkeypatch.setattr(PluginSkillService, "read_blobs", staticmethod(read))
    accessor = FolderAccessor()
    skills = MessageSkills(
        ("s1",), (SkillPackage(markdown=RELEASE, files=(_ref("t.md", b"t"),)),)
    )
    text = await deliver_message_skills(accessor, skills)
    assert "Use template.md." in text
    [folder] = accessor.folders.values()
    assert folder["t.md"] == (b"t", False)


@pytest.mark.django_db(transaction=True)
async def test_the_tool_writes_stored_bytes_by_default() -> None:
    stored = SkillStoreService().upload(base64.b64encode(SCRIPT).decode())
    ref = SkillFileRef(
        path="scripts/deploy.sh",
        sha256=stored["sha256"],
        size=stored["size"],
        executable=True,
    )
    accessor = FolderAccessor()
    result = await SkillTool(SkillCatalog([_entry(ref)])).execute(
        {"name": "deploy"}, _ctx(accessor)
    )
    assert result.metadata["path"] == FOLDER
    assert accessor.folders[FOLDER]["scripts/deploy.sh"] == (SCRIPT, True)
