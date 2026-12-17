"""Write and check the catalog lock file (``manage.py sync_mcp_catalog``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from apps.plugins.bundled import ICONS_DIR, LOCK_FILE
from apps.plugins.models import JsonObject
from apps.plugins.services.catalog import CATALOG, CatalogEntry, resolve_entry
from apps.plugins.services.catalog_lock import (
    Auth,
    CatalogLockError,
    LockedIcon,
    LockedServer,
    read_lock,
    render_lock,
)
from apps.plugins.services.icons import IconData, icon_from_bytes, resolve_icon
from apps.plugins.services.registry import fetch_server_document, probe_auth
from apps.plugins.services.registry_servers import (
    RegistryServer,
    choose_transport,
    parse_server,
)

FetchDocument = Callable[[str, str], JsonObject]
Probe = Callable[[str], Auth]
ResolveIcon = Callable[..., IconData | None]


@dataclass(frozen=True)
class SyncSources:
    """Where syncing reads from (tests replace the network)."""

    fetch_document: FetchDocument = fetch_server_document
    probe: Probe = probe_auth
    resolve_icon: ResolveIcon = resolve_icon


@dataclass
class SyncResult:
    """The entries written and the icon files kept."""

    entries: dict[str, LockedServer] = field(default_factory=dict[str, LockedServer])
    icon_files: set[str] = field(default_factory=set[str])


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
    document = sources.fetch_document(entry.registry_name, entry.version)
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
    keep_icons: frozenset[str] = frozenset({"opencuria.svg"}),
) -> SyncResult:
    """Fetch every allowlisted entry and rewrite the lock file and icons.

    Icon files no entry uses any more are removed (*keep_icons* stay).
    """
    sources = sources or SyncSources()
    icons_dir.mkdir(parents=True, exist_ok=True)
    result = SyncResult()
    for entry in CATALOG:
        locked, file = _sync_entry(entry, sources, icons_dir)
        result.entries[entry.registry_name] = locked
        if file:
            result.icon_files.add(file)
    lock_file.write_text(render_lock(result.entries), encoding="utf-8")
    for path in icons_dir.iterdir():
        if path.name not in result.icon_files | keep_icons:
            path.unlink()
    return result


def check_catalog(
    *, lock_file: Path = LOCK_FILE, icons_dir: Path = ICONS_DIR
) -> list[str]:
    """Return what is out of date between the allowlist and the lock (offline)."""
    try:
        lock = read_lock(lock_file)
    except CatalogLockError as exc:
        return [str(exc)]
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
    if lock_file.exists() and lock_file.read_text(encoding="utf-8") != render_lock(
        lock
    ):
        problems.append("The lock file is not in canonical form")
    return problems
