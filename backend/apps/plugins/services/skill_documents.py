"""SKILL.md documents and skill folders: parse, render and package skills.

Pure functions without database access, shared by the plugin service, the
runtime snapshot and the harness engines.

A skill is a folder (Agent Skills standard): a ``SKILL.md`` with frontmatter
and Markdown instructions, plus supporting files (``scripts/``,
``references/``, ``assets/``). :class:`SkillPackage` is that folder as the
engines receive it: the rendered SKILL.md and references to the other files,
whose bytes are loaded only when a folder has to be written.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

#: Agent Skills limits shared by Claude and Codex.
MAX_SKILL_NAME_LEN = 64
MAX_DESCRIPTION_LEN = 1024
MAX_COMPATIBILITY_LEN = 500
MAX_LICENSE_LEN = 255
MAX_ALLOWED_TOOLS_LEN = 1024
MAX_METADATA_ENTRIES = 32
MAX_METADATA_KEY_LEN = 64
MAX_METADATA_VALUE_LEN = 1024

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):[ \t]*(.*)$")
_NESTED_RE = re.compile(r"^[ \t]+([A-Za-z0-9_.-]+):[ \t]*(.*)$")
_NAME_RE = re.compile(r"[^a-z0-9]+")
_BLOCK_MARKERS = {"|", ">", "|-", ">-", "|+", ">+"}


@dataclass(frozen=True)
class SkillDocument:
    """A skill as authored: frontmatter fields plus Markdown body.

    Only ``name`` and ``description`` reach agents. ``allowed_tools`` is
    kept for display: OpenCuria's permission gates decide what runs.
    """

    name: str
    description: str
    body: str
    license: str = ""
    compatibility: str = ""
    allowed_tools: str = ""
    metadata: dict[str, str] = field(default_factory=dict[str, str])


def _scalar(raw: str) -> str:
    """Unquote one YAML scalar written on a single line."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return value.strip()


def _indented(line: str) -> bool:
    return not line.strip() or line[:1] in {" ", "\t"}


def _block(lines: list[str], index: int, marker: str) -> tuple[str, int]:
    """Read a folded or literal block scalar starting at *index*."""
    block: list[str] = []
    while index < len(lines) and _indented(lines[index]):
        block.append(lines[index].strip())
        index += 1
    joiner = "\n" if marker.startswith("|") else " "
    return joiner.join(part for part in block if part).strip(), index


def _mapping(lines: list[str], index: int) -> tuple[dict[str, str], int]:
    """Read a one-level mapping of scalars (the ``metadata`` field)."""
    values: dict[str, str] = {}
    while index < len(lines) and _indented(lines[index]):
        found = _NESTED_RE.match(lines[index])
        index += 1
        if found and len(values) < MAX_METADATA_ENTRIES:
            key = found.group(1)[:MAX_METADATA_KEY_LEN]
            values[key] = _scalar(found.group(2))[:MAX_METADATA_VALUE_LEN]
    return values, index


def _frontmatter(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return the scalar fields and the ``metadata`` mapping of frontmatter."""
    values: dict[str, str] = {}
    metadata: dict[str, str] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        found = _KEY_RE.match(lines[index])
        index += 1
        if not found:
            continue
        key, raw = found.group(1).lower(), found.group(2)
        if raw.strip() in _BLOCK_MARKERS:
            values[key], index = _block(lines, index, raw.strip())
        elif key == "metadata" and not raw.strip():
            metadata, index = _mapping(lines, index)
        else:
            values[key] = _scalar(raw)
    return values, metadata


def parse_skill_markdown(text: str) -> SkillDocument:
    """Split a SKILL.md into its frontmatter fields and body.

    Single-line ``key: value`` scalars, folded/literal block scalars and the
    one-level ``metadata`` mapping are read; other frontmatter is dropped.
    Text without frontmatter is returned as the body.
    """
    source = text or ""
    match = _FRONTMATTER_RE.match(source)
    if not match:
        return SkillDocument(name="", description="", body=source.strip())
    values, metadata = _frontmatter(match.group(1))
    return SkillDocument(
        name=values.get("name", ""),
        description=values.get("description", ""),
        body=source[match.end() :].strip(),
        license=values.get("license", "")[:MAX_LICENSE_LEN],
        compatibility=values.get("compatibility", "")[:MAX_COMPATIBILITY_LEN],
        allowed_tools=values.get("allowed-tools", "")[:MAX_ALLOWED_TOOLS_LEN],
        metadata=metadata,
    )


def default_description(body: str) -> str:
    """First prose line of *body*, used when a skill has no description."""
    for line in (body or "").splitlines():
        text = line.strip().lstrip("#").strip()
        if text and not text.startswith(("---", "```")):
            return text[:MAX_DESCRIPTION_LEN]
    return ""


def skill_identifier(slug: str) -> str:
    """Agent Skills ``name``: lowercase letters, digits and hyphens, ≤64."""
    value = _NAME_RE.sub("-", (slug or "").lower()).strip("-")
    return (value or "skill")[:MAX_SKILL_NAME_LEN].strip("-") or "skill"


def _yaml_text(value: str) -> str:
    """Quote a single-line YAML scalar safely."""
    flat = " ".join((value or "").split())
    return '"' + flat.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_skill_markdown(*, identifier: str, description: str, body: str) -> str:
    """Render a SKILL.md: frontmatter with name and description, then body.

    Only the fields agents need are written; ``allowed-tools`` never is, so
    no engine reads it as a grant.
    """
    return (
        "---\n"
        f"name: {skill_identifier(identifier)}\n"
        f"description: {_yaml_text(description or default_description(body))}\n"
        "---\n\n"
        f"{(body or '').strip()}\n"
    )


#: The instructions file of a skill folder.
SKILL_FILE = "SKILL.md"


@dataclass(frozen=True)
class SkillFileRef:
    """A supporting file of a skill folder: where it goes and its content hash."""

    path: str
    sha256: str
    size: int
    executable: bool = False


@dataclass(frozen=True)
class SkillPackage:
    """A skill folder as the engines write it.

    ``markdown`` is the rendered SKILL.md; ``files`` reference the other
    files (bytes are loaded by hash when the folder is written).
    """

    markdown: str
    files: tuple[SkillFileRef, ...] = ()

    @property
    def name(self) -> str:
        """The frontmatter name (the folder name agents invoke)."""
        return parse_skill_markdown(self.markdown).name

    @property
    def digest(self) -> str:
        """A hash of the whole folder: SKILL.md, file paths, hashes and modes."""
        manifest = json.dumps(
            [
                self.markdown,
                [[f.path, f.sha256, f.size, f.executable] for f in self.files],
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(manifest.encode()).hexdigest()

    @property
    def size(self) -> int:
        """Bytes of the folder: SKILL.md plus every file."""
        return len(self.markdown.encode()) + sum(f.size for f in self.files)


#: How skills reach engines: a SKILL.md text (no supporting files) or a folder.
SkillDocumentLike = str | SkillPackage


def as_skill_package(document: SkillDocumentLike) -> SkillPackage:
    """Return *document* as a folder (a bare SKILL.md has no other files)."""
    if isinstance(document, SkillPackage):
        return document
    return SkillPackage(markdown=document)
