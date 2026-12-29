"""Write and check the catalog lock file (``manage.py sync_mcp_catalog``).

Registry servers are fetched at their pinned versions (servers the registry
does not list bring their ``server.json`` from the allowlist); skill folders
are copied from their repositories at the pinned commits into
``bundled/skills/<owner>-<repo>/`` (each file with the suffix ``.vendored``)
after their license was checked.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from apps.plugins.bundled import ICONS_DIR, LOCK_FILE, SKILLS_DIR
from apps.plugins.models import JsonObject
from apps.plugins.services.catalog import CATALOG, CatalogEntry, resolve_entry
from apps.plugins.services.catalog_lock import (
    VENDORED_SUFFIX,
    Auth,
    CatalogLockError,
    LockedFile,
    LockedFolder,
    LockedIcon,
    LockedServer,
    LockedSkillSource,
    read_catalog_lock,
    render_lock,
)
from apps.plugins.services.catalog_skills import SKILL_PLUGINS, GitSkills
from apps.plugins.services.icons import IconData, icon_from_bytes, resolve_icon
from apps.plugins.services.licenses import LICENSE_FILES, PERMISSIVE, detect_license
from apps.plugins.services.registry import fetch_server_document, probe_auth
from apps.plugins.services.registry_servers import (
    RegistryServer,
    choose_transport,
    parse_server,
)
from apps.plugins.services.skill_documents import SKILL_FILE
from apps.plugins.services.skill_folders import (
    SkillFolderError,
    check_folder,
    normalize_path,
)
from apps.plugins.services.skill_imports import (
    GitSource,
    Tree,
    download_repository,
    skill_dirs,
)

FetchDocument = Callable[[str, str], JsonObject]
Probe = Callable[[str], Auth]
ResolveIcon = Callable[..., IconData | None]
FetchRepository = Callable[[GitSkills], Tree]


def fetch_repository(source: GitSkills) -> Tree:
    """Download a skill source's repository at its pinned commit."""
    owner, repo = source.repository.split("/", 1)
    return download_repository(GitSource(owner, repo, ref=source.commit))


@dataclass(frozen=True)
class SyncSources:
    """Where syncing reads from (tests replace the network)."""

    fetch_document: FetchDocument = fetch_server_document
    probe: Probe = probe_auth
    resolve_icon: ResolveIcon = resolve_icon
    fetch_repository: FetchRepository = fetch_repository


@dataclass
class SyncResult:
    """The entries written and the icon files kept."""

    entries: dict[str, LockedServer] = field(default_factory=dict[str, LockedServer])
    icon_files: set[str] = field(default_factory=set[str])
    skills: dict[str, LockedSkillSource] = field(
        default_factory=dict[str, LockedSkillSource]
    )


def skill_sources() -> list[GitSkills]:
    """Every skill source of the allowlist, once each."""
    sources: dict[str, GitSkills] = {}
    for entry in CATALOG:
        for source in entry.skills_from:
            sources.setdefault(source.key, source)
    for plugin in SKILL_PLUGINS:
        for source in plugin.skills:
            sources.setdefault(source.key, source)
    return list(sources.values())


def _license_text(tree: Tree, folder: str) -> tuple[str, str]:
    """Return the license file (folder first, then repository root) and its text."""
    for base in (folder, ""):
        for name in LICENSE_FILES:
            path = f"{base}/{name}" if base else name
            if path in tree.files:
                return path, tree.files[path][0].decode("utf-8", "replace")
    return "", ""


def _vendor_folder(
    source: GitSkills, tree: Tree, folder: str, skills_dir: Path
) -> LockedFolder:
    """Copy one skill folder below *skills_dir*; return what the lock records."""
    license_path, text = _license_text(tree, folder)
    found = detect_license(text)
    if found != source.license or found not in PERMISSIVE:
        raise CatalogLockError(
            f"{source.repository}/{folder}: license {found or 'unknown'} "
            f"({license_path or 'no license file'}), expected {source.license}"
        )
    target = skills_dir / source.vendor_dir / folder
    if target.exists():
        shutil.rmtree(target)
    files: dict[str, LockedFile] = {}
    sizes: dict[str, int] = {}
    prefix = f"{folder}/"
    for path, (data, executable) in sorted(tree.files.items()):
        if not path.startswith(prefix):
            continue
        relative = path[len(prefix) :]
        if source.excluded(relative):
            continue
        try:
            relative = normalize_path(relative)
        except SkillFolderError as exc:
            raise CatalogLockError(f"{source.repository}/{folder}: {exc}") from None
        destination = target / f"{relative}{VENDORED_SUFFIX}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        files[relative] = LockedFile(
            sha256=hashlib.sha256(data).hexdigest(), executable=executable
        )
        sizes[relative] = len(data)
    try:
        check_folder((path, size) for path, size in sizes.items() if path != SKILL_FILE)
    except SkillFolderError as exc:
        raise CatalogLockError(f"{source.repository}/{folder}: {exc}") from None
    if not license_path.startswith(prefix) and license_path:
        # The repository's license travels with its vendored folders.
        (
            skills_dir / source.vendor_dir / f"{license_path}{VENDORED_SUFFIX}"
        ).write_bytes(tree.files[license_path][0])
    return LockedFolder(dir=f"{source.vendor_dir}/{folder}", files=files)


def _sync_source(
    source: GitSkills, sources: SyncSources, skills_dir: Path
) -> LockedSkillSource:
    tree = sources.fetch_repository(source)
    if tree.commit and tree.commit != source.commit:
        raise CatalogLockError(
            f"{source.repository} returned {tree.commit}, not {source.commit}"
        )
    folders = [folder for folder in skill_dirs(tree.files) if source.wants(folder)]
    named = {path.strip("/") for path in source.paths if not path.endswith("/*")}
    missing = sorted(named - set(folders))
    if missing or not folders:
        raise CatalogLockError(
            f"{source.repository}@{source.commit[:12]} has no skill folder "
            f"{', '.join(missing) or ', '.join(source.paths)}"
        )
    return LockedSkillSource(
        repository=source.repository,
        commit=source.commit,
        license=source.license,
        folders={
            folder: _vendor_folder(source, tree, folder, skills_dir)
            for folder in folders
        },
    )


def _prune_vendored(skills_dir: Path, sources: Iterable[GitSkills]) -> None:
    """Remove vendored repositories no source names any more."""
    kept = {source.vendor_dir for source in sources}
    if not skills_dir.exists():
        return
    for path in skills_dir.iterdir():
        if path.is_dir() and path.name not in kept:
            shutil.rmtree(path)


def _icon(
    entry: CatalogEntry, server: RegistryServer, sources: SyncSources, icons_dir: Path
) -> IconData | None:
    if entry.icon:
        data = (icons_dir / entry.icon).read_bytes()
        kind = "image/svg+xml" if entry.icon.endswith(".svg") else "image/png"
        return icon_from_bytes(data, kind, source="override")
    return sources.resolve_icon(server, simple_icon=entry.simple_icon)


def _sync_entry(
    entry: CatalogEntry, sources: SyncSources, icons_dir: Path
) -> tuple[LockedServer, str | None]:
    document = (
        sources.fetch_document(entry.registry_name, entry.version)
        if entry.in_registry
        else entry.server_document()
    )
    server = parse_server(document)
    choice = choose_transport(server, remote_url=entry.remote_url)
    auth: Auth = sources.probe(choice.url) if choice.transport != "stdio" else "none"
    icon = _icon(entry, server, sources, icons_dir)
    locked_icon = None
    if icon is not None:
        title = entry.title or server.display_title
        # An override is kept in its sanitized form, so its hash holds.
        file = entry.icon or f"{title.lower().replace(' ', '-')}.{icon.extension}"
        (icons_dir / file).write_bytes(icon.data)
        locked_icon = LockedIcon(
            file=file,
            content_type=icon.content_type,
            sha256=icon.sha256,
            source=icon.source,
        )
    locked = LockedServer(
        name=entry.registry_name,
        version=entry.version,
        server=document,
        auth=auth,
        icon=locked_icon,
    )
    resolve_entry(entry, locked)  # Fails on entries the catalog cannot ship.
    return locked, locked_icon.file if locked_icon else None


def sync_catalog(
    *,
    sources: SyncSources | None = None,
    lock_file: Path = LOCK_FILE,
    icons_dir: Path = ICONS_DIR,
    skills_dir: Path = SKILLS_DIR,
    keep_icons: frozenset[str] = frozenset({"opencuria.svg"}),
) -> SyncResult:
    """Fetch every allowlisted entry and skill source; rewrite lock, icons, skills.

    Icon files no entry uses any more are removed (*keep_icons* and the
    icons of skills-only plugins stay), and so are vendored repositories no
    source names.
    """
    sources = sources or SyncSources()
    icons_dir.mkdir(parents=True, exist_ok=True)
    result = SyncResult()
    for entry in CATALOG:
        locked, file = _sync_entry(entry, sources, icons_dir)
        result.entries[entry.registry_name] = locked
        if file:
            result.icon_files.add(file)
    allowlisted = skill_sources()
    for source in allowlisted:
        result.skills[source.key] = _sync_source(source, sources, skills_dir)
    _prune_vendored(skills_dir, allowlisted)
    lock_file.write_text(render_lock(result.entries, result.skills), encoding="utf-8")
    kept = keep_icons | {plugin.icon for plugin in SKILL_PLUGINS if plugin.icon}
    for path in icons_dir.iterdir():
        if path.name not in result.icon_files | kept:
            path.unlink()
    return result


def _check_skills(skills: dict[str, LockedSkillSource], skills_dir: Path) -> list[str]:
    problems: list[str] = []
    wanted = {source.key: source for source in skill_sources()}
    problems.extend(
        f"Skill source {key} is locked but not in the allowlist"
        for key in sorted(set(skills) - set(wanted))
    )
    for key, source in wanted.items():
        locked = skills.get(key)
        if locked is None or locked.license != source.license:
            problems.append(f"Skill source {key} is not in the lock")
            continue
        for folder in locked.folders.values():
            for path in folder.files:
                try:
                    folder.read(path, skills_dir)
                except CatalogLockError as exc:
                    problems.append(str(exc))
    return problems


def check_catalog(
    *,
    lock_file: Path = LOCK_FILE,
    icons_dir: Path = ICONS_DIR,
    skills_dir: Path = SKILLS_DIR,
) -> list[str]:
    """Return what is out of date between the allowlist and the lock (offline)."""
    try:
        catalog_lock = read_catalog_lock(lock_file)
    except CatalogLockError as exc:
        return [str(exc)]
    lock = catalog_lock.servers
    problems: list[str] = []
    names = {entry.registry_name for entry in CATALOG}
    problems.extend(
        f"{name} is locked but not in the allowlist"
        for name in sorted(set(lock) - names)
    )
    for entry in CATALOG:
        locked = lock.get(entry.registry_name)
        if locked is None:
            problems.append(f"{entry.registry_name} is not in the lock")
            continue
        try:
            resolve_entry(entry, locked)
            if locked.icon is not None:
                locked.icon.read(icons_dir)
        except CatalogLockError as exc:
            problems.append(str(exc))
    problems.extend(_check_skills(catalog_lock.skills, skills_dir))
    if lock_file.exists() and lock_file.read_text(encoding="utf-8") != render_lock(
        lock, catalog_lock.skills
    ):
        problems.append("The lock file is not in canonical form")
    return problems
