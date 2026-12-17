"""Syncing writes the lock file and icons; checking needs no network."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from apps.plugins.bundled import ICONS_DIR, LOCK_FILE
from apps.plugins.models import JsonObject
from apps.plugins.services import catalog_sync
from apps.plugins.services.catalog import CATALOG
from apps.plugins.services.catalog_lock import (
    Auth,
    CatalogLockError,
    LockedServer,
    read_lock,
    render_lock,
)
from apps.plugins.services.catalog_sync import SyncSources, check_catalog, sync_catalog
from apps.plugins.services.icons import IconData
from apps.plugins.services.registry_servers import RegistryServer

LOCK = read_lock()


def offline_sources() -> SyncSources:
    """Answer like the registry did when the lock file was written."""

    def fetch_document(name: str, version: str) -> JsonObject:
        assert LOCK[name].version == version
        return LOCK[name].server

    def probe(url: str) -> Auth:
        return next(
            entry.auth
            for entry in LOCK.values()
            if url in str(entry.server.get("remotes"))
        )

    def resolve_icon(server: RegistryServer, *, simple_icon: str) -> IconData | None:
        icon = LOCK[server.name].icon
        if icon is None:
            return None
        return IconData(icon.content_type, icon.read(), icon.source)

    return SyncSources(fetch_document, probe, resolve_icon)


def test_the_checked_in_lock_matches_the_allowlist():
    assert check_catalog() == []
    assert set(LOCK) == {entry.registry_name for entry in CATALOG}


def test_syncing_reproduces_the_lock_and_drops_stale_icons(tmp_path: Path):
    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "stale.svg").write_text("<svg/>")
    shutil.copy(ICONS_DIR / "opencuria.svg", icons / "opencuria.svg")
    lock_file = tmp_path / "catalog.lock.json"

    result = sync_catalog(
        sources=offline_sources(), lock_file=lock_file, icons_dir=icons
    )

    assert lock_file.read_text() == LOCK_FILE.read_text()
    assert set(result.entries) == set(LOCK)
    assert sorted(path.name for path in icons.iterdir()) == sorted(
        {*result.icon_files, "opencuria.svg"}
    )
    assert check_catalog(lock_file=lock_file, icons_dir=icons) == []


def test_overrides_are_stored_sanitized_so_their_hash_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "custom.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><script/><path d="M0 0"/></svg>'
    )
    entries = (replace(CATALOG[0], icon="custom.svg"),)
    monkeypatch.setattr(catalog_sync, "CATALOG", entries)
    lock_file = tmp_path / "lock.json"

    result = sync_catalog(
        sources=offline_sources(), lock_file=lock_file, icons_dir=icons
    )

    icon = result.entries[CATALOG[0].registry_name].icon
    assert icon is not None
    assert (icon.file, icon.source) == ("custom.svg", "override")
    assert b"script" not in (icons / "custom.svg").read_bytes()
    assert icon.read(icons)


def test_checking_names_every_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lock_file = tmp_path / "lock.json"
    first, *rest = CATALOG
    stale: dict[str, LockedServer] = {
        first.registry_name: replace(LOCK[first.registry_name], version="0.0.0"),
        "com.example/extra": LockedServer("com.example/extra", "1", {}),
    }
    lock_file.write_text(render_lock(stale).replace("\n", "", 1))
    monkeypatch.setattr(catalog_sync, "CATALOG", (first, rest[0]))

    problems = check_catalog(lock_file=lock_file, icons_dir=ICONS_DIR)

    assert problems == [
        "com.example/extra is locked but not in the allowlist",
        (
            f"{first.registry_name} is locked at 0.0.0, not {first.version}; "
            "run sync_mcp_catalog"
        ),
        f"{rest[0].registry_name} is not in the lock",
        "The lock file is not in canonical form",
    ]


def test_an_unreadable_lock_is_one_problem(tmp_path: Path):
    lock_file = tmp_path / "lock.json"
    lock_file.write_text("[]")
    assert check_catalog(lock_file=lock_file) == [
        "The catalog lock file has no servers"
    ]


def test_entries_the_catalog_cannot_ship_fail_the_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    entry = replace(
        CATALOG[0], registry_name="io.example/secret", version="1", remote_url=""
    )
    monkeypatch.setattr(catalog_sync, "CATALOG", (entry,))
    sources = SyncSources(
        fetch_document=lambda name, version: {
            "name": name,
            "version": version,
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "secret",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [{"name": "TOKEN", "isSecret": True}],
                }
            ],
        },
        resolve_icon=lambda server, simple_icon: None,
    )

    with pytest.raises(CatalogLockError, match="cannot ship: TOKEN"):
        sync_catalog(
            sources=sources, lock_file=tmp_path / "lock.json", icons_dir=tmp_path
        )
