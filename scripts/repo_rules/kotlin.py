"""Kotlin sources that run on a plain JVM, without the platform.

The native entries of the TypeScript layout rule excuse Android, Expo and JNI
code, which only a device runs; a Kotlin class without such code is plain
logic and gets a JVM unit test (``src/test``) like any other module.
"""

from __future__ import annotations

import re

_PLATFORM_IMPORT = re.compile(
    r"^\s*import\s+(?:android|androidx|expo|com\.facebook)\.", re.MULTILINE
)
_EXTERNAL_FUN = re.compile(r"\bexternal\s+fun\b")


def plain_kotlin(path: str, text: str) -> bool:
    """Whether a Kotlin file imports no Android, Expo or React Native code and binds no JNI."""
    return (
        path.endswith(".kt")
        and not _PLATFORM_IMPORT.search(text)
        and not _EXTERNAL_FUN.search(text)
    )
