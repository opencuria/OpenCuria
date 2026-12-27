"""Compare two versions of the REST API's OpenAPI document with oasdiff.

oasdiff knows what breaks a client of the older document. Everything it lists counts,
also what it only warns of (a parameter without effect), and also removals that were
announced: they wait for the next major version.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import cast

from release.tools import run

PATH = "contracts/openapi.json"
#: Severities that differ from oasdiff's own. What it lets pass after an announcement
#: stays forbidden; clients ignore keys they do not know, whatever a schema says.
SEVERITIES = {
    "api-path-removed-with-deprecation": "err",
    "api-removed-with-deprecation": "err",
    "request-parameter-removed-with-deprecation": "err",
    "request-property-removed-with-deprecation": "err",
    "response-required-property-removed-with-deprecation": "err",
    "webhook-removed-with-deprecation": "err",
    "response-optional-property-added": "info",
    "response-required-property-added": "info",
}


def differences(older: str, newer: str) -> list[str]:
    """Return a line for every change of *newer* that breaks clients of *older*.

    Raises:
        ReleaseError: oasdiff is missing or cannot read a document.
    """
    with tempfile.TemporaryDirectory(prefix="oasdiff-") as folder:
        files = [Path(folder, name) for name in ("older.json", "newer.json")]
        for file, text in zip(files, (older, newer), strict=True):
            file.write_text(text, encoding="utf-8")
        levels = Path(folder, "levels")
        levels.write_text(
            "".join(f"{change} {level}\n" for change, level in SEVERITIES.items()),
            encoding="utf-8",
        )
        report = run(
            [
                *("oasdiff", "breaking", *map(str, files), "--format", "json"),
                *("--severity-levels", str(levels)),
            ]
        )
    changes = cast("list[dict[str, object]]", json.loads(report))
    return [
        f"{change.get('operation', '')} {change.get('path', '')}: {change['text']}"
        for change in changes
    ]
