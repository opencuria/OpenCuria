"""The catalog lock file: registry entries and icons of the allowlisted servers.

``manage.py sync_mcp_catalog`` writes it; seeding reads it. Each entry keeps
the registry's ``server.json`` verbatim (immutable per version), how the
chosen remote authenticates and the bundled icon, so installs need no
registry access and every change shows up as a reviewable diff.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from apps.plugins.bundled import ICONS_DIR, LOCK_FILE
from apps.plugins.models import JsonObject

REGISTRY_URL = "https://registry.modelcontextprotocol.io"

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


def read_lock(path: Path = LOCK_FILE) -> dict[str, LockedServer]:
    """Return the locked entries by registry name (none without a lock file)."""
    try:
        document: JsonValue = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise CatalogLockError("The catalog lock file is not valid JSON") from None
    servers = document.get("servers") if isinstance(document, dict) else None
    if not isinstance(servers, dict):
        raise CatalogLockError("The catalog lock file has no servers")
    return {name: _locked(name, raw) for name, raw in servers.items()}


def render_lock(entries: dict[str, LockedServer]) -> str:
    """Serialize entries deterministically (sorted, two-space indent)."""
    servers: dict[str, JsonValue] = {}
    for name in sorted(entries):
        entry = asdict(entries[name])
        del entry["name"]
        if entry["icon"] is None:
            del entry["icon"]
        servers[name] = entry
    document = {"registry": REGISTRY_URL, "servers": servers}
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
