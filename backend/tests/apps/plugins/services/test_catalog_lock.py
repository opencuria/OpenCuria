"""The catalog lock file: deterministic, validated and tamper-evident."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from apps.plugins.services.catalog_lock import (
    Auth,
    CatalogLock,
    CatalogLockError,
    LockedIcon,
    LockedServer,
    read_catalog_lock,
    render_lock,
)


def locked(
    name: str = "app.acme/acme", *, auth: Auth = "none", icon: LockedIcon | None = None
) -> LockedServer:
    return LockedServer(
        name=name,
        version="1",
        server={"name": name, "version": "1"},
        auth=auth,
        icon=icon,
    )


def test_entries_round_trip_sorted_and_canonical(tmp_path: Path):
    icon = LockedIcon("acme.svg", "image/svg+xml", "a" * 64, "registry")
    entries = {
        "b.test/b": locked("b.test/b"),
        "app.acme/acme": locked(auth="oauth", icon=icon),
    }
    text = render_lock(entries)
    path = tmp_path / "lock.json"
    path.write_text(text)

    assert read_catalog_lock(path).servers == entries
    assert list(json.loads(text)["servers"]) == ["app.acme/acme", "b.test/b"]
    assert "icon" not in json.loads(text)["servers"]["b.test/b"]
    assert render_lock(read_catalog_lock(path).servers) == text


def test_a_missing_lock_file_has_no_entries(tmp_path: Path):
    assert read_catalog_lock(tmp_path / "missing.json") == CatalogLock({}, {})


@pytest.mark.parametrize(
    "document",
    [
        "{not json",
        json.dumps({"servers": []}),
        json.dumps({"servers": {"a": "x"}}),
        json.dumps({"servers": {"a": {"version": "1"}}}),
        json.dumps({"servers": {"a": {"version": "1", "server": {}, "auth": "basic"}}}),
        json.dumps(
            {"servers": {"a": {"version": "1", "server": {}, "icon": {"file": "a"}}}}
        ),
    ],
)
def test_malformed_lock_files_are_refused(tmp_path: Path, document: str):
    path = tmp_path / "lock.json"
    path.write_text(document)
    with pytest.raises(CatalogLockError):
        read_catalog_lock(path)


def test_icons_are_read_only_inside_the_icons_and_with_their_hash(tmp_path: Path):
    data = b"<svg/>"
    (tmp_path / "acme.svg").write_bytes(data)
    good = LockedIcon("acme.svg", "image/svg+xml", hashlib.sha256(data).hexdigest(), "")

    assert good.read(tmp_path) == data
    with pytest.raises(CatalogLockError, match="does not match"):
        LockedIcon("acme.svg", "image/svg+xml", "0" * 64, "").read(tmp_path)
    with pytest.raises(CatalogLockError, match="missing"):
        LockedIcon("gone.svg", "image/svg+xml", "0" * 64, "").read(tmp_path)
    with pytest.raises(CatalogLockError, match="outside"):
        LockedIcon("../escape.svg", "image/svg+xml", "0" * 64, "").read(tmp_path)
