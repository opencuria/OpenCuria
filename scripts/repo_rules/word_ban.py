"""Word ban: wording that marks shims and unfinished work has no place in the tree.

Matched case-insensitively as whole words, where identifiers count as words
split at ``_``, ``-``, digits and camelCase humps (``legacy_mode``,
``isLegacy`` and ``LEGACY`` all match ``legacy``):

* ``legacy``, ``compat`` (also as ``*_compat`` shim names) and ``deprecated``;
* ``backward compat...`` / ``backwards-compat...`` in any separator form;
  plain "compatible" stays allowed (the ``openai-compatible`` provider).

Task markers ``FIXME``, ``XXX`` and ``HACK`` (any case) and ``TODO`` (upper case
only: "todo" and ``TodoList`` name the harness's todo feature) are matched as
standalone tokens and pass when the same line carries an issue reference
``(#123)`` or a URL.

Language and tool syntax is not our wording and never matches: the Kotlin and
Java ``@Deprecated`` annotation on an ``override`` (the platform deprecated the
API we must implement), Pyright's ``reportDeprecated`` rule, typescript-eslint's
``no-deprecated`` rule and compiler warning flags such as
``-Wdeprecated-implementations``. Generated and vendored files are out of scope
(``scope.py``); patch files are judged by their added lines only. Anything else
needs an ``ALLOWLIST`` entry with a reason, and an entry nothing uses fails.

Code kept for older versions has one accepted form: the marker ``LEGACY(<id>)``
with an id that ``compatibility.toml`` registers (its ``[legacy.<id>]`` table).
``compatibility.py`` checks markers and register against each other.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass

from repo_rules.repository import matches

BANNED_WORDS = frozenset({"legacy", "compat", "deprecated"})
_BACKWARD = frozenset({"backward", "backwards"})
_ALNUM_RUN = re.compile(r"[A-Za-z0-9]+")
_HUMP = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_MARKER = re.compile(r"(?<![A-Za-z0-9_])(?:TODO|(?i:FIXME|XXX|HACK))(?![A-Za-z0-9_])")
_ISSUE_REFERENCE = re.compile(r"\(#\d+\)|https?://\S+")

# The Kotlin/Java annotation, accepted only when the line or the next one overrides.
_OVERRIDE_ANNOTATION = re.compile(r"@Deprecated\b")
_OVERRIDE = re.compile(r"(?<![\w-])override(?![\w-])")

# Language and tool syntax that contains a banned word but is not our wording.
SYNTAX = (
    re.compile(r"\breportDeprecated\b"),  # Pyright rule name
    re.compile(r"(?<![\w-])no-deprecated\b"),  # @typescript-eslint/no-deprecated
    re.compile(r"(?<![\w-])-W(?:no-)?deprecated[\w-]*"),  # compiler warning flags
)

#: The register of what is kept for older versions, and its table of entries.
REGISTER = "compatibility.toml"
REGISTER_TABLE = "legacy"
_ENTRY_ID = r"[a-z0-9]+(?:-[a-z0-9]+)*"
ENTRY_ID = re.compile(_ENTRY_ID)
MARKER = re.compile(rf"(?<![A-Za-z0-9_])LEGACY\((?P<id>{_ENTRY_ID})\)")
_REGISTER_HEADER = re.compile(rf"^\[legacy\.(?P<id>{_ENTRY_ID})\]$")


def marker(entry_id: str) -> str:
    """Return the marker of a registered entry as it stands in the code."""
    return f"LEGACY({entry_id})"


@dataclass(frozen=True)
class AllowEntry:
    """A further accepted occurrence: files (glob), the text it covers, a reason."""

    path: str
    pattern: str
    reason: str


ALLOWLIST: tuple[AllowEntry, ...] = (
    AllowEntry(
        "mobile/**",
        r"\b(?:AppCompat\w*|BundleCompat|ContextCompat|ViewCompat|WindowCompat"
        r"|WindowInsetsCompat|(?:get)?Notification(?:Channel|Manager)?Compat)\b",
        "AndroidX library names (androidx.appcompat, androidx.core *Compat).",
    ),
    AllowEntry(
        "backend/apps/harness/engines/claude/sdk_internals.py",
        r"\b_mcp_compat\b",
        "Import path of a module inside the Claude Agent SDK.",
    ),
    AllowEntry(
        "mobile/test/setup.cjs",
        r"\bspecs_DEPRECATED\b",
        "Path of a React Native module that the Jest setup mocks.",
    ),
    AllowEntry(
        "scripts/repo_rules/**word_ban.py",
        r".+",
        "The rule defines the banned words; its tests hold synthetic violations.",
    ),
)
#: The files of this rule, which hold banned words and synthetic markers.
OWN_FILES = ALLOWLIST[-1].path


@dataclass(frozen=True)
class Hit:
    """One banned occurrence in a file (line 0 means the path itself)."""

    path: str
    line: int
    column: int
    text: str

    def __str__(self) -> str:
        """Format the hit like a compiler diagnostic."""
        return (
            f"{self.path}:{self.line}:{self.column + 1}: banned wording {self.text!r}"
        )


def _words(line: str) -> Iterator[tuple[int, int, str]]:
    """Yield (start, end, word) for every word, identifiers split into parts."""
    for run in _ALNUM_RUN.finditer(line):
        for hump in _HUMP.finditer(run.group()):
            yield run.start() + hump.start(), run.start() + hump.end(), hump.group()


def find_banned(line: str, next_line: str = "") -> list[tuple[int, int]]:
    """Return the (start, end) spans of banned wording in one line of text.

    ``next_line`` is the following line; it tells whether a ``@Deprecated``
    annotation sits on an override.
    """
    spans: list[tuple[int, int]] = []
    words = list(_words(line))
    index = 0
    while index < len(words):
        start, end, word = words[index]
        index += 1
        if word.lower() in _BACKWARD and index < len(words):
            next_start, next_end, next_word = words[index]
            gap = line[end:next_start]
            if next_word.lower().startswith("compat") and gap in {"", " ", "-", "_"}:
                spans.append((start, next_end))
                index += 1
                continue
        if word.lower() in BANNED_WORDS:
            spans.append((start, end))
    if not _ISSUE_REFERENCE.search(line):
        spans.extend(marker.span() for marker in _MARKER.finditer(line))
    syntax = [match.span() for pattern in SYNTAX for match in pattern.finditer(line)]
    if _OVERRIDE.search(line) or _OVERRIDE.match(next_line.lstrip()):
        syntax.extend(m.span() for m in _OVERRIDE_ANNOTATION.finditer(line))
    return sorted(span for span in spans if not _covered(span, syntax))


def _covered(span: tuple[int, int], covers: Iterable[tuple[int, int]]) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in covers)


def _judged_lines(path: str, text: str) -> Iterator[tuple[int, str, str]]:
    """Yield (number, line, next line) for the lines the rule judges.

    Patch files are judged by their added lines only.
    """
    lines = text.splitlines()
    patch = path.endswith(".patch")
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if not patch:
            yield index + 1, line, following
        elif line.startswith("+") and not line.startswith("+++"):
            yield index + 1, line[1:], following[1:]


class WordBan:
    """Collects hits over many files and tracks which allowlist entries are used."""

    def __init__(
        self,
        registered: Collection[str],
        allowlist: tuple[AllowEntry, ...] = ALLOWLIST,
    ) -> None:
        """Compile the allowlist; markers of the *registered* ids are accepted."""
        self._registered = frozenset(registered)
        self._allowlist = [(entry, re.compile(entry.pattern)) for entry in allowlist]
        self._used: set[AllowEntry] = set()
        self.hits: list[Hit] = []

    def check(self, path: str, text: str | None) -> None:
        """Judge a path and, for text files, its content."""
        self._check_line(path, 0, path)
        if text is None:
            return
        for number, line, following in _judged_lines(path, text):
            self._check_line(path, number, line, following)

    def _check_line(
        self, path: str, number: int, line: str, following: str = ""
    ) -> None:
        spans = [
            span
            for span in find_banned(line, following)
            if not _covered(span, self._markers(path, line))
        ]
        if not spans:
            return
        entries = [(e, rx) for e, rx in self._allowlist if matches(path, e.path)]
        allowed = [(e, m.span()) for e, rx in entries for m in rx.finditer(line)]
        for span in spans:
            covering = [entry for entry, cover in allowed if _covered(span, [cover])]
            if covering:
                self._used.update(covering)
            else:
                self.hits.append(Hit(path, number, span[0], line[span[0] : span[1]]))

    def _markers(self, path: str, line: str) -> Iterator[tuple[int, int]]:
        """Yield the spans of registered markers (in the register: its headers)."""
        form = _REGISTER_HEADER if path == REGISTER else MARKER
        for match in form.finditer(line):
            if match["id"] in self._registered:
                yield match.span()

    def allowlist_problems(self) -> list[str]:
        """Return entries without a reason and entries no occurrence used (stale)."""
        problems: list[str] = []
        for entry, _ in self._allowlist:
            if not entry.reason.strip():
                problems.append(f"{entry.path} {entry.pattern!r}: entry needs a reason")
            if entry not in self._used:
                problems.append(
                    f"{entry.path} {entry.pattern!r}: stale entry, nothing uses it"
                )
        return problems
