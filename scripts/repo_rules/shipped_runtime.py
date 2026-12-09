"""The Computer Use runtime ships as one version that every consumer names.

Installed runtimes reject changed bytes, so every source change ships under a
new version (``packages/computer-use/README.md``). The runner carries the
asset of exactly that version (archive, spec and notices); the package, its
lockfile entry, the protocol constant, the runner and the backend name the
same version. An older asset left behind, a missing asset file or a consumer
naming another version fails. The package's own tests check that the asset
holds the files built from the current sources.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import cast

PACKAGE = "packages/computer-use/package.json"
LOCKFILE = "package-lock.json"
ASSET_FOLDER = "runner/src/runtime/assets/"
ASSET_KINDS = ("tar.gz", "json", "NOTICES.txt")
_ASSET_FILE = re.compile(
    r"computer-use-(?P<version>.+?)\.(?P<kind>tar\.gz|json|NOTICES\.txt)\Z"
)
_PYTHON_VERSION = re.compile(r'^VERSION = "(?P<version>[^"]*)"$', re.MULTILINE)
#: Every source file that names the shipped version, with how it names it.
CONSTANTS: Mapping[str, re.Pattern[str]] = {
    "packages/computer-use/src/protocol.ts": re.compile(
        r'^export const VERSION = "(?P<version>[^"]*)";$', re.MULTILINE
    ),
    "runner/src/runtime/artifacts/computer_use_artifact.py": _PYTHON_VERSION,
    "backend/apps/plugins/bundled/computer_use.py": _PYTHON_VERSION,
}


def _json_version(text: str | None, *keys: str) -> str | None:
    """Return the string at *keys* in a JSON document, or None."""
    if text is None:
        return None
    try:
        value: object = json.loads(text)
    except ValueError:
        return None
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = cast("dict[str, object]", value).get(key)
    return value if isinstance(value, str) else None


def _asset_versions(texts: Mapping[str, str | None]) -> dict[str, set[str]]:
    """Return the kinds of asset file tracked per runtime version."""
    versions: dict[str, set[str]] = {}
    for path in texts:
        if not path.startswith(ASSET_FOLDER):
            continue
        found = _ASSET_FILE.match(path.removeprefix(ASSET_FOLDER))
        if found is not None:
            versions.setdefault(found["version"], set()).add(found["kind"])
    return versions


def _constant_problems(texts: Mapping[str, str | None], version: str) -> list[str]:
    problems: list[str] = []
    for path, pattern in CONSTANTS.items():
        named = [found["version"] for found in pattern.finditer(texts.get(path) or "")]
        if len(named) != 1:
            problems.append(f"{path}: needs exactly one VERSION constant")
        elif named[0] != version:
            problems.append(f"{path}: names {named[0]}, the package ships {version}")
    return problems


def _asset_problems(texts: Mapping[str, str | None], version: str) -> list[str]:
    assets = _asset_versions(texts)
    problems = [
        f"{ASSET_FOLDER}computer-use-{stale}.*: stale asset, the package ships "
        f"{version}; delete it"
        for stale in sorted(assets.keys() - {version})
    ]
    shipped = assets.get(version, set())
    problems.extend(
        f"{ASSET_FOLDER}computer-use-{version}.{kind}: missing; run build.mjs and "
        "pack.py"
        for kind in ASSET_KINDS
        if kind not in shipped
    )
    spec = f"{ASSET_FOLDER}computer-use-{version}.json"
    if "json" in shipped and _json_version(texts[spec], "manifest", "version") != (
        version
    ):
        problems.append(f"{spec}: its manifest does not name version {version}")
    return problems


def version_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return every place that disagrees with the package's version.

    *texts* maps every tracked path to its text (None for binary files).
    """
    version = _json_version(texts.get(PACKAGE), "version")
    if version is None:
        return [f"{PACKAGE}: no version"]
    problems: list[str] = []
    locked = _json_version(
        texts.get(LOCKFILE), "packages", "packages/computer-use", "version"
    )
    if locked != version:
        problems.append(
            f"{LOCKFILE}: packages/computer-use is {locked}, the package is {version}; "
            "run npm install"
        )
    problems.extend(_constant_problems(texts, version))
    problems.extend(_asset_problems(texts, version))
    return problems
