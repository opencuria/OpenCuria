"""One encrypted, owner-fenced, replace-in-place Codex checkpoint per session."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol, cast

from pydantic import TypeAdapter

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.skill_trees import (
    BlobLoader,
    SkillFolder,
    SkillRoot,
    SkillTreeError,
    sync_skill_folders,
)
from apps.harness.repositories.engine_transcripts import (
    HarnessEngineRepository,
    OwnedCheckpoint,
)
from apps.harness.tools.skill import load_skill_blobs
from apps.plugins.services.skill_documents import (
    SkillPackage,
    as_skill_package,
    parse_skill_markdown,
    render_skill_markdown,
    skill_identifier,
)
from common.database_outages import outlast_outage_sync

from .errors import CodexRecoveryError
from .rollout_media import strip_snapshot_media
from .state_io import (
    MAX_SNAPSHOT,
    MAX_SNAPSHOT_CHUNKS,
    MAX_STATE_BYTES,
    MAX_STATE_FILES,
    SNAPSHOT_CHUNK_SIZE,
    STATE_PROGRAM,
)

SUBPATH = "codex/checkpoint-v1"
MAX_SKILLS = 128
MAX_SKILL_BYTES = 64 * 1024


def home_for(session_id: str) -> str:
    """Return the session-isolated managed Codex home."""
    return f"/workspace/.opencuria/harness/codex/{uuid.UUID(str(session_id))}/config"


def validate_snapshot(record: object, home: str) -> None:
    """Reject foreign homes, unsafe artifacts, corruption and oversized state."""
    if not isinstance(record, dict) or set(record) != {"version", "home", "files"}:
        raise ValueError("Invalid Codex checkpoint record")
    if record["version"] != 1 or record["home"] != home:
        raise ValueError("Codex checkpoint belongs to a different managed home")
    files = record["files"]
    if not isinstance(files, list) or not 0 < len(files) <= MAX_STATE_FILES:
        raise ValueError("Invalid Codex checkpoint file count")
    seen: set[str] = set()
    total = 0

    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "data", "sha256"}:
            raise ValueError("Invalid Codex checkpoint file")
        name = item["path"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(
                r"(?:(?:state|thread_history|queue|goals|memories(?:_v2)?)_\d+\.sqlite|"
                r"(?:memories|memories_v2)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.md|"
                r"(?:sessions|archived_sessions)/\d{4}/\d{2}/\d{2}/rollout-[A-Za-z0-9T_.:-]+\.jsonl)",
                name,
            )
            or name in seen
        ):
            raise ValueError("Unsafe Codex checkpoint path")
        seen.add(name)
        if not isinstance(item["data"], str) or len(item["data"]) > MAX_SNAPSHOT:
            raise ValueError("Oversized Codex checkpoint file")
        data = base64.b64decode(item["data"], validate=True)
        total += len(data)
        if (
            total > MAX_STATE_BYTES
            or hashlib.sha256(data).hexdigest() != item["sha256"]
        ):
            raise ValueError("Corrupt or oversized Codex checkpoint")
    if not any(name.startswith("sessions/") for name in seen):
        raise ValueError("Codex checkpoint has no rollout")


class CheckpointStore(Protocol):
    """Where a thread's encrypted, owner-fenced checkpoint lives."""

    async def load(self, external_id: str, home: str) -> dict[str, Any]:
        """Return the thread's one validated checkpoint entry."""
        ...

    async def save(
        self, external_id: str, generation: str, snapshot: dict[str, Any]
    ) -> None:
        """Replace the thread's checkpoint with *generation*."""
        ...


class CodexSessionStore:
    """Production adapter; execution supplies its current durable ownership fence.

    ``run_id`` and ``owner_token`` are mandatory for writes. Loads remain scoped
    to the explicitly authorized session and external thread. Atomic replacement
    bounds encrypted database growth and cannot erase the last valid checkpoint
    when persistence fails. A failed/dirty generation is never auto-restored.
    """

    def __init__(
        self,
        *,
        session_id: uuid.UUID | str,
        external_session_id: str = "",
        run_id: uuid.UUID | str | None = None,
        owner_token: uuid.UUID | str | None = None,
        repository: type[HarnessEngineRepository] | None = None,
    ) -> None:
        """Bind a store to its session and current durable run ownership."""
        self.session_id = uuid.UUID(str(session_id))
        self.external_session_id = str(external_session_id or "")
        if self.external_session_id:
            uuid.UUID(self.external_session_id)
        self.run_id = run_id
        self.owner_token = owner_token
        self.repository = repository or HarnessEngineRepository

    async def load(self, external_id: str, home: str) -> dict[str, Any]:
        """Load exactly one validated generation for the authorized thread."""
        uuid.UUID(external_id)
        if self.external_session_id and self.external_session_id != external_id:
            raise ValueError("Codex checkpoint thread mismatch")
        rows = await outlast_outage_sync(
            partial(
                self.repository.list_transcript_entries,
                self.session_id,
                external_session_id=external_id,
                subpath=SUBPATH,
            )
        )
        if len(rows) != 1:
            raise CodexRecoveryError(
                "Codex checkpoint missing; fork or start a new conversation"
            )
        entry = rows[0]
        if set(entry) != {"uuid", "generation", "snapshot"}:
            raise ValueError("Invalid Codex stored checkpoint")
        generation = entry["generation"]
        uuid.UUID(str(generation))
        if entry["uuid"] != generation:
            raise ValueError("Invalid Codex checkpoint generation")
        validate_snapshot(entry["snapshot"], home)
        return entry

    async def save(
        self, external_id: str, generation: str, snapshot: dict[str, Any]
    ) -> None:
        """Validate then atomically replace a checkpoint through the repository.

        Inline rollout images are replaced by a notice first; the image files
        stay in the workspace and never reach the encrypted checkpoint.
        """
        uuid.UUID(external_id)
        uuid.UUID(generation)
        validate_snapshot(snapshot, home_for(str(self.session_id)))
        snapshot = strip_snapshot_media(snapshot)
        if not self.run_id or not self.owner_token:
            raise RuntimeError("Codex checkpoint requires durable run ownership")

        # The turn is done; a repeated replacement leaves the same checkpoint.
        await outlast_outage_sync(
            self.repository.replace_owned_checkpoint,
            OwnedCheckpoint(
                session_id=self.session_id,
                run_id=self.run_id,
                owner_token=self.owner_token,
                external_session_id=external_id,
                subpath=SUBPATH,
                generation=generation,
                snapshot=snapshot,
            ),
        )
        self.external_session_id = external_id


async def state_action(
    accessor: WorkspaceAccessor, action: str, home: str, *args: str
) -> str:
    """Execute one bounded managed-state operation inside the workspace."""
    result = await accessor.exec_wait(
        ["python3", "-I", "-c", STATE_PROGRAM, action, home, *args], timeout=45
    )
    if result.exit_code:
        raise RuntimeError(f"Codex managed state {action} failed")
    return result.stdout.strip()


@dataclass(frozen=True)
class ResponseUsage:
    """The tokens of one response of the model."""

    input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class OpenCalls:
    """What the thread's own record says about the calls of its running turn."""

    #: The calls without a recorded result: the tool of each by its id.
    calls: dict[str, str]
    #: How many scripts of the model run.
    scripts: int
    #: The calls that ended since the oldest of these scripts began.
    carried_out: list[str]
    #: Whether the state is small enough for a checkpoint.
    fits: bool
    #: The responses Codex has not added to a total it reported.
    unreported: list[ResponseUsage] = field(default_factory=list[ResponseUsage])


_OPEN_CALLS = TypeAdapter(OpenCalls)


async def read_open_calls(
    accessor: WorkspaceAccessor, home: str, thread: str
) -> OpenCalls:
    """Read from *home* what the running turn of *thread* waits for."""
    return _OPEN_CALLS.validate_json(
        await state_action(accessor, "calls", home, thread)
    )


async def restore_snapshot(
    accessor: WorkspaceAccessor,
    home: str,
    snapshot: dict[str, Any],
    *,
    keep_skills: bool = False,
) -> None:
    """Replace the managed home by *snapshot*, maybe but for its skill folders.

    It is uploaded in pieces that respect the shared 10 MiB file-write ceiling.
    """
    validate_snapshot(snapshot, home)
    payload = json.dumps(snapshot, separators=(",", ":")).encode()
    if len(payload) > MAX_SNAPSHOT:
        raise ValueError("Oversized Codex restore")
    await state_action(accessor, "prepare", home)
    parent = home.rsplit("/", 1)[0]
    count = 0
    for index, offset in enumerate(range(0, len(payload), SNAPSHOT_CHUNK_SIZE)):
        await accessor.write_file(
            f"{parent}/restore-{index}.part",
            payload[offset : offset + SNAPSHOT_CHUNK_SIZE],
            mode=0o600,
        )
        count += 1
    await state_action(
        accessor, "assemble", home, str(count), hashlib.sha256(payload).hexdigest()
    )
    await state_action(
        accessor, "restore", home, *(["keep-skills"] if keep_skills else [])
    )


async def capture(accessor: WorkspaceAccessor, home: str) -> dict[str, Any]:
    """Read checked no-follow snapshot chunks and validate their total digest."""
    checksum = await state_action(accessor, "snapshot", home)
    digest, count = checksum.split(":")
    if not count.isdigit() or not 1 <= int(count) <= MAX_SNAPSHOT_CHUNKS:
        raise ValueError("Invalid Codex snapshot chunks")
    payload = bytearray()
    try:
        for index in range(int(count)):
            stored = await accessor.read_file_no_follow(
                home.rsplit("/", 1)[0] + f"/snapshot-{index}.part",
                max_size=SNAPSHOT_CHUNK_SIZE,
            )
            if stored.truncated or len(payload) + len(stored.content) > MAX_SNAPSHOT:
                raise ValueError("Codex checkpoint read was incomplete")
            payload.extend(stored.content)
    finally:
        await state_action(accessor, "purge", home)
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("Codex checkpoint checksum mismatch")
    record = json.loads(payload)
    validate_snapshot(record, home)
    return record


def codex_skill_folders(skills: object) -> list[SkillFolder]:
    """Validate selected skills and name their folders (frontmatter names).

    Codex discovers skills by their SKILL.md; the folder name only has to be
    unique.
    """
    if not isinstance(skills, list | tuple):
        raise TypeError("Codex skills must be a list of at most 128 skills")
    items = list(cast("Sequence[object]", skills))
    if len(items) > MAX_SKILLS:
        raise ValueError("Codex skills must be a list of at most 128 skills")
    folders: list[SkillFolder] = []
    used: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, str | SkillPackage):
            raise TypeError("Codex skills must be SKILL.md texts or folders")
        package = as_skill_package(item)
        if len(package.markdown.encode()) > MAX_SKILL_BYTES:
            raise ValueError("Codex skill body exceeds the managed size limit")
        if not package.markdown.strip():
            continue
        document = parse_skill_markdown(package.markdown)
        name = skill_identifier(document.name or f"opencuria-skill-{index + 1:03d}")
        base, suffix = name, 2
        while name in used:
            name = f"{base[:60]}-{suffix}"
            suffix += 1
        used.add(name)
        markdown = package.markdown.strip()
        if not markdown.startswith("---\n"):
            markdown = render_skill_markdown(
                identifier=name, description="OpenCuria selected skill", body=markdown
            ).strip()
        folders.append(
            SkillFolder(name, SkillPackage(markdown=markdown, files=package.files))
        )
    return folders


async def materialize_skills(
    accessor: WorkspaceAccessor,
    home: str,
    skills: object,
    *,
    load: BlobLoader = load_skill_blobs,
) -> None:
    """Publish selected skill folders through native Codex discovery, not prompts.

    Only folders OpenCuria wrote are replaced or removed; Codex's own skills
    stay.
    """
    folders = codex_skill_folders(skills)
    if not folders:
        # The home is fresh or restored without skills: nothing to remove.
        return
    try:
        await sync_skill_folders(
            accessor, SkillRoot(f"{home}/skills", prune="managed"), folders, load=load
        )
    except SkillTreeError:
        raise ValueError("Codex skill folders could not be written") from None


@dataclass(frozen=True)
class ThreadCheckpoint:
    """The stored checkpoint a run's managed home restores.

    An empty *external_id* starts a fresh home; otherwise the store must hold
    exactly *generation* of that thread.
    """

    store: CheckpointStore | None
    external_id: str
    generation: object


async def prepare_home(
    accessor: WorkspaceAccessor,
    home: str,
    checkpoint: ThreadCheckpoint,
    skills: object,
    *,
    adopted: bool = False,
) -> None:
    """Restore the thread's checkpoint into *home* (or start fresh) with skills.

    A turn that was *adopted* from another worker keeps the skills it began with.
    """
    if checkpoint.external_id:
        if checkpoint.store is None:
            raise CodexRecoveryError(
                "Codex resume checkpoint unavailable; fork or start a new conversation"
            )
        stored = await checkpoint.store.load(checkpoint.external_id, home)
        if stored["generation"] != checkpoint.generation:
            raise CodexRecoveryError(
                "Codex checkpoint generation mismatch; fork or start a new conversation"
            )
        await restore_snapshot(accessor, home, stored["snapshot"], keep_skills=adopted)
    else:
        await state_action(accessor, "fresh", home)
    if not adopted:
        await materialize_skills(accessor, home, skills)
