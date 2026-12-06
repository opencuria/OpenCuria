"""The pinned KasmVNC and noVNC client manifests."""

from __future__ import annotations

import re
from pathlib import Path

from apps.runners.realtime import kasmvnc_client


def test_manifest_lists_only_typed_runtime_files():
    files = kasmvnc_client.client_files()

    assert files["vnc.html"] == files["index.html"]
    assert {"dist/main.bundle.js", "package.json"} <= files.keys()
    for path, digest in files.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert kasmvnc_client.lookup_client_file(f"/{path}") is not None, path
    for path in ("/", "/index.php", "/po/de.po", "/vnc.html?x", "/../vnc.html"):
        assert kasmvnc_client.lookup_client_file(path) is None


def test_manifest_matches_the_kasmvnc_release_installed_in_desktop_images():
    """Regenerate the manifest with scripts/kasmvnc_client_manifest.py on upgrade."""
    recipe = (
        Path(kasmvnc_client.__file__).parents[1] / "scripts" / "qemu_desktop_session.sh"
    ).read_text()
    versions = set(re.findall(r"KasmVNC/releases/download/v([\d.]+)/", recipe))

    assert versions == {kasmvnc_client._manifest()["version"]}


def test_guest_os_selects_the_viewer_and_manifests_are_typed():
    assert kasmvnc_client.client_for_guest("windows") == kasmvnc_client.NOVNC
    assert kasmvnc_client.client_for_guest("linux") == kasmvnc_client.KASMVNC
    assert kasmvnc_client.client_for_guest(None) == kasmvnc_client.KASMVNC
    files = kasmvnc_client.client_files(kasmvnc_client.NOVNC)
    assert {"vnc.html", "core/rfb.js", "app/ui.js", "defaults.json"} <= files.keys()
    for path in files:
        assert kasmvnc_client.lookup_client_file(f"/{path}", kasmvnc_client.NOVNC)
    missing = kasmvnc_client.lookup_client_file(
        "/dist/main.bundle.js", kasmvnc_client.NOVNC
    )
    assert missing is None
