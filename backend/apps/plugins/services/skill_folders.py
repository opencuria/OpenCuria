"""Rules for the files of a skill folder: paths, counts and sizes.

Pure functions shared by the plugin editor, the imports and the catalog.
A skill folder holds its ``SKILL.md`` (stored as the skill's body) and up to
:data:`MAX_SKILL_FILES` supporting files. Paths are relative POSIX paths
without ``.``/``..`` segments, backslashes or control characters; folders
never contain links (imports skip them).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

from apps.plugins.services.skill_documents import SKILL_FILE

#: Supporting files per skill (SKILL.md not counted).
MAX_SKILL_FILES = 500
#: Bytes of one supporting file.
MAX_SKILL_FILE_BYTES = 8 * 1024 * 1024
#: Bytes of all supporting files of one skill.
MAX_SKILL_FOLDER_BYTES = 25 * 1024 * 1024
MAX_PATH_LENGTH = 255
MAX_PATH_DEPTH = 12

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._+@=,()\[\]~ -]+$")


class SkillFolderError(ValueError):
    """A skill folder breaks the path, count or size rules."""


@dataclass(frozen=True)
class FolderFile:
    """A supporting file with its bytes (imports and uploads)."""

    path: str
    data: bytes
    executable: bool = False

    @property
    def sha256(self) -> str:
        """The content hash the file is stored under."""
        return hashlib.sha256(self.data).hexdigest()


def normalize_path(raw: str) -> str:
    """Return a skill file path in canonical form or raise SkillFolderError.

    Leading ``./`` and repeated slashes are dropped; absolute paths, ``.``
    and ``..`` segments, backslashes and characters outside a portable set
    are refused.
    """
    path = (raw or "").strip()
    if not path or "\\" in path or path.startswith("/"):
        raise SkillFolderError(f"Skill file path {raw!r} is not a relative path")
    segments = [part for part in path.split("/") if part not in {"", "."}]
    if not segments:
        raise SkillFolderError(f"Skill file path {raw!r} is empty")
    for segment in segments:
        if segment == ".." or not _SEGMENT_RE.match(segment):
            raise SkillFolderError(f"Skill file path {raw!r} is not allowed")
        if segment != segment.strip() or segment.endswith("."):
            raise SkillFolderError(f"Skill file path {raw!r} is not allowed")
    normalized = "/".join(segments)
    if len(normalized) > MAX_PATH_LENGTH or len(segments) > MAX_PATH_DEPTH:
        raise SkillFolderError(f"Skill file path {raw!r} is too long")
    return normalized


def is_skill_file(path: str) -> bool:
    """Whether *path* is the folder's SKILL.md (stored as the skill body)."""
    return path.lower() == SKILL_FILE.lower()


def check_folder(entries: Iterable[tuple[str, int]]) -> None:
    """Check (path, size) pairs of one folder against the limits.

    Paths must already be normalized; they must be unique regardless of
    case (Windows and macOS workspaces) and must not use a file as folder.

    Raises:
        SkillFolderError: When a rule is broken.
    """
    seen: dict[str, str] = {}
    total = 0
    count = 0
    for path, size in entries:
        count += 1
        if is_skill_file(path):
            raise SkillFolderError("SKILL.md is the skill's instructions, not a file")
        if size > MAX_SKILL_FILE_BYTES:
            raise SkillFolderError(
                f"Skill file {path!r} is larger than "
                f"{MAX_SKILL_FILE_BYTES // (1024 * 1024)} MiB"
            )
        key = path.lower()
        if key in seen:
            raise SkillFolderError(f"Skill file {path!r} appears twice")
        seen[key] = path
        total += size
    if count > MAX_SKILL_FILES:
        raise SkillFolderError(f"A skill holds at most {MAX_SKILL_FILES} files")
    if total > MAX_SKILL_FOLDER_BYTES:
        raise SkillFolderError(
            f"A skill's files hold at most {MAX_SKILL_FOLDER_BYTES // (1024 * 1024)} MiB"
        )
    for key in seen:
        parts = key.split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in seen:
                raise SkillFolderError(
                    f"Skill file {seen[key]!r} lies inside the file "
                    f"{seen['/'.join(parts[:depth])]!r}"
                )


def looks_executable(data: bytes) -> bool:
    """Guess the executable bit of a file whose mode is unknown (a shebang)."""
    return data.startswith(b"#!")
