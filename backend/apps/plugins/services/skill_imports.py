"""Import Agent Skills folders from GitHub, skills.sh names and ZIP archives.

Skills have no registry: they are folders with a ``SKILL.md`` in Git
repositories (skills.sh and similar directories index GitHub). An import
pins the commit it read (the archive's commit id) so the source link names
exactly what was imported. Imported skills are third-party content that
OpenCuria did not review; the editor says so.

Archives are read in memory, never extracted to disk: only regular files
below a skill folder are kept, links and special files are skipped.
"""

from __future__ import annotations

import io
import posixpath
import re
import stat
import tarfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import quote, urlparse

from apps.plugins.services import egress
from apps.plugins.services.skill_documents import (
    SKILL_FILE,
    default_description,
    parse_skill_markdown,
)
from apps.plugins.services.skill_folders import (
    FolderFile,
    SkillFolderError,
    check_folder,
    is_skill_file,
    looks_executable,
    normalize_path,
)

#: Compressed size of a downloaded repository archive or an uploaded ZIP.
MAX_ARCHIVE_BYTES = 60 * 1024 * 1024
#: Uncompressed bytes read from one archive.
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 20_000
#: Skills one import returns.
MAX_IMPORTED_SKILLS = 50
ARCHIVE_SECONDS = 90.0
CODELOAD = "https://codeload.github.com"

_NAME_RE = r"[A-Za-z0-9_.-]+"
_SHORT_RE = re.compile(rf"^({_NAME_RE})/({_NAME_RE})(?:/(.+))?$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class SkillImportError(ValueError):
    """An import source cannot be read; the message is safe to show."""


@dataclass(frozen=True)
class GitSource:
    """A folder in a GitHub repository, optionally a skill name to pick.

    ``ref`` empty means the default branch; ``skill`` (skills.sh names)
    picks the skill with that folder or frontmatter name.
    """

    owner: str
    repo: str
    ref: str = ""
    path: str = ""
    skill: str = ""


@dataclass(frozen=True)
class ImportedSkill:
    """A skill folder read from a source, ready to store."""

    name: str
    description: str
    body: str
    license: str = ""
    compatibility: str = ""
    allowed_tools: str = ""
    source_url: str = ""
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    files: tuple[FolderFile, ...] = ()


@dataclass
class ImportResult:
    """The skills found and what was left out."""

    skills: list[ImportedSkill] = field(default_factory=list[ImportedSkill])
    notices: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class Tree:
    """Regular files of an archive by repository path: bytes and executable bit."""

    files: dict[str, tuple[bytes, bool]]
    commit: str = ""


def _github_path(parts: list[str]) -> GitSource:
    owner, repo, rest = parts[0], parts[1].removesuffix(".git"), parts[2:]
    if not rest:
        return GitSource(owner, repo)
    if rest[0] not in {"tree", "blob"} or len(rest) < 2:
        raise SkillImportError("Use a GitHub link to a repository or a folder")
    path = "/".join(rest[2:])
    if rest[0] == "blob":
        path = posixpath.dirname(path)
    return GitSource(owner, repo, ref=rest[1], path=path.strip("/"))


def parse_source(text: str) -> GitSource:
    """Read a GitHub URL, a skills.sh URL, ``owner/repo`` or ``owner/repo/skill``.

    Raises:
        SkillImportError: For anything else.
    """
    raw = (text or "").strip()
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        parts = [part for part in parsed.path.split("/") if part]
        host = (parsed.hostname or "").lower()
        if host in {"github.com", "www.github.com"} and len(parts) >= 2:
            return _github_path(parts)
        if host in {"skills.sh", "www.skills.sh"} and len(parts) >= 2:
            raw = "/".join(parts)
        else:
            raise SkillImportError(
                "Use a GitHub or skills.sh link, owner/repo or owner/repo/skill"
            )
    match = _SHORT_RE.match(raw)
    if not match:
        raise SkillImportError(
            "Use a GitHub or skills.sh link, owner/repo or owner/repo/skill"
        )
    owner, repo, skill = match.group(1), match.group(2), match.group(3) or ""
    if "/" in skill:
        return GitSource(owner, repo, path=skill.strip("/"))
    return GitSource(owner, repo, skill=skill)


def _member_mode(member: tarfile.TarInfo) -> bool:
    return bool(member.mode & stat.S_IXUSR)


def read_tar(data: bytes, *, within: str = "") -> Tree:
    """Return the regular files of a GitHub tarball (top folder stripped).

    Only files below *within* are read (all for an empty *within*).
    """
    files: dict[str, tuple[bytes, bool]] = {}
    total = 0
    prefix = within.strip("/") + "/" if within.strip("/") else ""
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            commit = str(archive.pax_headers.get("comment", "") or "")
            for index, member in enumerate(archive):
                if index >= MAX_ARCHIVE_ENTRIES:
                    raise SkillImportError("The repository has too many files")
                if not member.isreg():
                    continue
                path = member.name.split("/", 1)[1] if "/" in member.name else ""
                if not path or not path.startswith(prefix):
                    continue
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    raise SkillImportError("The repository is too large to import")
                extracted = archive.extractfile(member)
                if extracted is not None:
                    files[path] = (extracted.read(), _member_mode(member))
    except (tarfile.TarError, OSError, EOFError):
        raise SkillImportError("The archive cannot be read") from None
    return Tree(files=files, commit=commit if _SHA_RE.match(commit) else "")


def _zip_executable(info: zipfile.ZipInfo, data: bytes) -> bool | None:
    """Return the executable bit, or None for links and special files."""
    mode = info.external_attr >> 16
    if mode and not stat.S_ISREG(mode):
        return None
    return bool(mode & stat.S_IXUSR) if mode else looks_executable(data)


def read_zip(data: bytes) -> Tree:
    """Return the regular files of a ZIP archive (links are skipped)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise SkillImportError("The file is not a ZIP archive") from None
    files: dict[str, tuple[bytes, bool]] = {}
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise SkillImportError("The archive has too many files")
        if sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
            raise SkillImportError("The archive is too large")
        for info in infos:
            if info.is_dir() or "__MACOSX/" in info.filename:
                continue
            try:
                content = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError):
                raise SkillImportError("The archive cannot be read") from None
            executable = _zip_executable(info, content)
            if executable is not None:
                files[info.filename.lstrip("/")] = (content, executable)
    return Tree(files=files)


def skill_dirs(paths: Iterable[str], within: str = "") -> list[str]:
    """Return the folders below *within* that hold a SKILL.md, outermost first.

    A skill folder inside another skill folder is part of it, not a skill.
    """
    prefix = within.strip("/")
    found = sorted(
        posixpath.dirname(path)
        for path in paths
        if posixpath.basename(path) == SKILL_FILE
        and (
            not prefix
            or path == f"{prefix}/{SKILL_FILE}"
            or path.startswith(prefix + "/")
        )
    )
    dirs: list[str] = []
    for folder in found:
        if any(folder.startswith(f"{outer}/") or not outer for outer in dirs):
            continue
        dirs.append(folder)
    return dirs


def _decode(data: bytes, path: str) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SkillImportError(f"{path} is not UTF-8 text") from None


def folder_skill(
    tree: Tree, folder: str, *, source_url: str, notices: list[str]
) -> ImportedSkill:
    """Build the skill of one folder of *tree*.

    Files whose paths cannot exist in a workspace are left out (noted);
    a folder over the limits is refused.
    """
    prefix = f"{folder}/" if folder else ""
    markdown = _decode(tree.files[f"{prefix}{SKILL_FILE}"][0], f"{prefix}{SKILL_FILE}")
    document = parse_skill_markdown(markdown)
    name = document.name or posixpath.basename(folder) or "skill"
    files: list[FolderFile] = []
    for path, (content, executable) in sorted(tree.files.items()):
        if not path.startswith(prefix):
            continue
        relative = path[len(prefix) :]
        if is_skill_file(relative):
            continue
        try:
            normalized = normalize_path(relative)
        except SkillFolderError:
            notices.append(f"{name}: left out {relative!r} (unsupported file name)")
            continue
        files.append(FolderFile(normalized, content, executable))
    try:
        check_folder((item.path, len(item.data)) for item in files)
    except SkillFolderError as exc:
        raise SkillImportError(f"{name}: {exc}") from None
    return ImportedSkill(
        name=name,
        description=document.description or default_description(document.body),
        body=document.body or markdown.strip(),
        license=document.license,
        compatibility=document.compatibility,
        allowed_tools=document.allowed_tools,
        source_url=source_url,
        metadata=dict(document.metadata),
        files=tuple(files),
    )


def _wanted(skill: ImportedSkill, folder: str, wanted: str) -> bool:
    target = wanted.strip().lower()
    return target in {skill.name.lower(), posixpath.basename(folder).lower()}


def skills_from_tree(
    tree: Tree, *, within: str = "", wanted: str = "", source: GitSource | None = None
) -> ImportResult:
    """Return the skills of *tree* below *within* (or the one named *wanted*)."""
    result = ImportResult()
    folders = skill_dirs(tree.files, within)
    if not folders:
        raise SkillImportError("No SKILL.md found at this source")
    for folder in folders:
        url = ""
        if source is not None and tree.commit:
            url = (
                f"https://github.com/{source.owner}/{source.repo}/tree/"
                f"{tree.commit}/{quote(folder)}"
            ).rstrip("/")
        skill = folder_skill(tree, folder, source_url=url, notices=result.notices)
        if wanted and not _wanted(skill, folder, wanted):
            continue
        result.skills.append(skill)
        if len(result.skills) >= MAX_IMPORTED_SKILLS:
            result.notices.append(
                f"Only the first {MAX_IMPORTED_SKILLS} skills were imported"
            )
            break
    if not result.skills:
        raise SkillImportError(f"No skill named {wanted!r} found at this source")
    return result


def download_repository(source: GitSource) -> Tree:
    """Download a GitHub repository at *source.ref* (default branch: HEAD)."""
    ref = quote(source.ref or "HEAD", safe="")
    url = f"{CODELOAD}/{quote(source.owner)}/{quote(source.repo)}/tar.gz/{ref}"
    try:
        response = egress.get(url, max_bytes=MAX_ARCHIVE_BYTES, seconds=ARCHIVE_SECONDS)
    except egress.PublicFetchError as exc:
        raise SkillImportError(f"GitHub could not be reached: {exc}") from None
    if response.status == 404:
        raise SkillImportError("Repository or branch not found (public repos only)")
    if response.status != 200:
        raise SkillImportError(f"GitHub answered {response.status}")
    return read_tar(response.body, within=source.path)


def import_from_git(text: str) -> ImportResult:
    """Import the skills a GitHub or skills.sh source names."""
    source = parse_source(text)
    tree = download_repository(source)
    return skills_from_tree(
        tree, within=source.path, wanted=source.skill, source=source
    )


def import_from_zip(data: bytes) -> ImportResult:
    """Import the skills of an uploaded ZIP archive."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise SkillImportError("The archive is too large")
    tree = read_zip(data)
    if f"{SKILL_FILE}" in tree.files or any(
        path.endswith(f"/{SKILL_FILE}") for path in tree.files
    ):
        return skills_from_tree(tree)
    raise SkillImportError("The archive holds no SKILL.md")
