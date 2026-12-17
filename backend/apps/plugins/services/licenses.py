"""Recognize the permissive licenses vendored catalog skills may carry.

OpenCuria is AGPL-3.0; skill folders copied into it must come with a license
that allows that and whose text travels with them. The catalog sync reads
the license file of a skill folder (or of its repository) and refuses any
other license than the one the allowlist declares.
"""

from __future__ import annotations

import re

#: License files the sync looks for, folder first, then repository root.
LICENSE_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENCE", "COPYING")

#: SPDX identifiers vendored skills may use, with phrases of their text.
_SIGNATURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Apache-2.0", ("apache license", "version 2.0")),
    ("MIT", ("permission is hereby granted, free of charge", "mit license")),
    (
        "BSD-3-Clause",
        ("redistribution and use in source and binary forms", "neither the name"),
    ),
    ("BSD-2-Clause", ("redistribution and use in source and binary forms",)),
    ("ISC", ("permission to use, copy, modify, and/or distribute this software",)),
    ("MPL-2.0", ("mozilla public license", "version 2.0")),
    ("CC0-1.0", ("cc0 1.0 universal",)),
)
PERMISSIVE = frozenset(spdx for spdx, _ in _SIGNATURES)


def detect_license(text: str) -> str:
    """Return the SPDX id of a license text, or ``""`` when unknown.

    MIT texts are recognized by their permission notice even without the
    title line.
    """
    flat = re.sub(r"\s+", " ", text or "").lower()
    for spdx, phrases in _SIGNATURES:
        if spdx == "MIT":
            if phrases[0] in flat:
                return spdx
            continue
        if all(phrase in flat for phrase in phrases):
            return spdx
    return ""
