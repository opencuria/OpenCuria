"""The catalog lock file: registry entries and icons of the allowlisted servers.

``manage.py sync_mcp_catalog`` writes it; seeding reads it. Each entry keeps
the registry's ``server.json`` verbatim (immutable per version; for a server
the registry does not list, the allowlist's), how the chosen remote
authenticates and the bundled icon, so installs need no registry access and
every change shows up as a reviewable diff.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from apps.plugins.bundled import ICONS_DIR, LOCK_FILE, SKILLS_DIR
from apps.plugins.models import JsonObject

REGISTRY_URL = "https://registry.modelcontextprotocol.io"
#: Appended to every vendored skill file, so no tool of this repository takes
#: third-party scripts for its own source; seeding drops it again.
VENDORED_SUFFIX = ".vendored"

Auth = Literal["none", "oauth"]


class CatalogLockError(ValueError):
    """The lock file or a bundled icon is missing, malformed or tampered with."""


@dataclass(frozen=True)
class LockedIcon:
    """A bundled icon file, its media type, hash and where it came from."""

    file: str
    content_type: str
    sha256: str
    source: str

    def read(self, icons_dir: Path = ICONS_DIR) -> bytes:
        """Return the icon bytes after checking them against the hash."""
        path = icons_dir / self.file
        if path.parent != icons_dir:
            raise CatalogLockError(f"Icon {self.file!r} lies outside the icons")
        try:
            data = path.read_bytes()
        except OSError:
            raise CatalogLockError(f"Icon {self.file!r} is missing") from None
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise CatalogLockError(f"Icon {self.file!r} does not match its hash")
        return data


@dataclass(frozen=True)
class LockedServer:
    """One allowlisted registry entry as synced."""

    name: str
    version: str
    server: JsonObject
    auth: Auth = "none"
    icon: LockedIcon | None = None


@dataclass(frozen=True)
class LockedFile:
    """A vendored file of a skill folder: its hash and executable bit."""

    sha256: str
    executable: bool = False


@dataclass(frozen=True)
class LockedFolder:
    """A vendored skill folder: where it lies below ``bundled/skills``."""

    dir: str
    files: dict[str, LockedFile]

    def read(self, path: str, skills_dir: Path = SKILLS_DIR) -> bytes:
        """Return one vendored file after checking it against its hash."""
        locked = self.files.get(path)
        target = (skills_dir / self.dir / f"{path}{VENDORED_SUFFIX}").resolve()
        if locked is None or not target.is_relative_to(skills_dir.resolve()):
            raise CatalogLockError(f"{self.dir}/{path} is not a vendored file")
        try:
            data = target.read_bytes()
        except OSError:
            raise CatalogLockError(
                f"Vendored file {self.dir}/{path} is missing"
            ) from None
        if hashlib.sha256(data).hexdigest() != locked.sha256:
            raise CatalogLockError(f"Vendored file {self.dir}/{path} was changed")
        return data


@dataclass(frozen=True)
class LockedSkillSource:
    """Skill folders vendored from one repository at one commit."""

    repository: str
    commit: str
    license: str
    folders: dict[str, LockedFolder]


def _locked_folder(name: str, raw: JsonValue) -> LockedFolder:
    if not isinstance(raw, dict) or not isinstance(raw.get("dir"), str):
        raise CatalogLockError(f"Skill folder {name!r} is malformed")
    files_raw = raw.get("files")
    if not isinstance(files_raw, dict):
        raise CatalogLockError(f"Skill folder {name!r} has no files")
    files: dict[str, LockedFile] = {}
    for path, entry in files_raw.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
            raise CatalogLockError(f"Skill file {name}/{path} is malformed")
        files[path] = LockedFile(
            sha256=str(entry["sha256"]), executable=entry.get("executable") is True
        )
    return LockedFolder(dir=str(raw["dir"]), files=files)


def _locked_source(key: str, raw: JsonValue) -> LockedSkillSource:
    if not isinstance(raw, dict):
        raise CatalogLockError(f"Skill source {key!r} is malformed")
    values = {name: raw.get(name) for name in ("repository", "commit", "license")}
    folders = raw.get("folders")
    if not all(isinstance(v, str) and v for v in values.values()) or not isinstance(
        folders, dict
    ):
        raise CatalogLockError(f"Skill source {key!r} is malformed")
    return LockedSkillSource(
        repository=str(values["repository"]),
        commit=str(values["commit"]),
        license=str(values["license"]),
        folders={path: _locked_folder(path, item) for path, item in folders.items()},
    )


def source_key(repository: str, commit: str) -> str:
    """Return the lock key of a skill source."""
    return f"{repository}@{commit}"


def _locked(name: str, raw: JsonValue) -> LockedServer:
    if not isinstance(raw, dict):
        raise CatalogLockError(f"Lock entry {name!r} is malformed")
    server, icon = raw.get("server"), raw.get("icon")
    version, auth = raw.get("version"), raw.get("auth", "none")
    if not isinstance(server, dict) or not isinstance(version, str):
        raise CatalogLockError(f"Lock entry {name!r} is malformed")
    if auth not in {"none", "oauth"}:
        raise CatalogLockError(f"Lock entry {name!r} has an unknown auth")
    locked_icon = None
    if isinstance(icon, dict):
        fields = {key: icon.get(key) for key in ("file", "content_type", "sha256")}
        if not all(isinstance(value, str) and value for value in fields.values()):
            raise CatalogLockError(f"Lock entry {name!r} has a malformed icon")
        locked_icon = LockedIcon(
            file=str(fields["file"]),
            content_type=str(fields["content_type"]),
            sha256=str(fields["sha256"]),
            source=str(icon.get("source") or ""),
        )
    return LockedServer(
        name=name,
        version=version,
        server=server,
        auth="oauth" if auth == "oauth" else "none",
        icon=locked_icon,
    )


@dataclass(frozen=True)
class CatalogLock:
    """The lock file: registry servers by name, skill sources by key."""

    servers: dict[str, LockedServer]
    skills: dict[str, LockedSkillSource]


def read_catalog_lock(path: Path = LOCK_FILE) -> CatalogLock:
    """Return the whole lock (empty without a lock file)."""
    try:
        document: JsonValue = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CatalogLock(servers={}, skills={})
    except (OSError, ValueError):
        raise CatalogLockError("The catalog lock file is not valid JSON") from None
    if not isinstance(document, dict):
        raise CatalogLockError("The catalog lock file has no servers")
    servers = document.get("servers")
    if not isinstance(servers, dict):
        raise CatalogLockError("The catalog lock file has no servers")
    skills = document.get("skills") or {}
    if not isinstance(skills, dict):
        raise CatalogLockError("The catalog lock file has malformed skills")
    return CatalogLock(
        servers={name: _locked(name, raw) for name, raw in servers.items()},
        skills={key: _locked_source(key, raw) for key, raw in skills.items()},
    )


def _render_source(source: LockedSkillSource) -> JsonValue:
    return {
        "commit": source.commit,
        "folders": {
            path: {
                "dir": folder.dir,
                "files": {
                    name: (
                        {"executable": True, "sha256": item.sha256}
                        if item.executable
                        else {"sha256": item.sha256}
                    )
                    for name, item in sorted(folder.files.items())
                },
            }
            for path, folder in sorted(source.folders.items())
        },
        "license": source.license,
        "repository": source.repository,
    }


def render_lock(
    entries: dict[str, LockedServer],
    skills: dict[str, LockedSkillSource] | None = None,
) -> str:
    """Serialize entries deterministically (sorted, two-space indent)."""
    servers: dict[str, JsonValue] = {}
    for name in sorted(entries):
        entry = asdict(entries[name])
        del entry["name"]
        if entry["icon"] is None:
            del entry["icon"]
        servers[name] = entry
    document: dict[str, JsonValue] = {"registry": REGISTRY_URL, "servers": servers}
    if skills:
        document["skills"] = {
            key: _render_source(skills[key]) for key in sorted(skills)
        }
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
