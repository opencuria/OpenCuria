"""ESLint owner exemptions that still name files using what they own.

A workspace ESLint config exempts owners from a ban with a block of literal
``files`` globs: ``restrictedGlobals([...])`` lets those files use the named
globals, ``'<rule>': 'off'`` lifts a rule, ``restrictedSyntax({ allowReExports:
true })`` allows re-exports; ``packageConfigs(dir, runtime, [...])`` lets a
whole package's sources use the named globals. Each exemption must match
tracked files of its workspace, and each glob must match a file that still
shows what the exemption allows, so an owner that was renamed, deleted or
stopped using the API fails here instead of silently widening the exemption to
nothing, and a file added to an owner's list must use the exemption too.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from repo_rules.repository import matches

CONFIG_NAME = "eslint.config.ts"

_FILES = re.compile(r"\bfiles:\s*\[([^\]]*)\]")
_STRING = re.compile(r"""['"]([^'"]+)['"]""")
_OWNED_GLOBALS = re.compile(r"\brestrictedGlobals\(\s*\[([^\]]*)\]")
_PACKAGE_OWNS = re.compile(r"\bpackageConfigs\([^\[\)]*\[([^\]]*)\]\s*,?\s*\)")
_RULE_OFF = re.compile(r"""['"]([\w@/-]+)['"]\s*:\s*['"]off['"]""")
_RE_EXPORTS = re.compile(r"\ballowReExports:\s*true\b")
_RE_EXPORT = re.compile(r"^\s*export\s+(?:\*|\{[^}]*\})\s+from\s", re.MULTILINE)

#: What a matched file shows when a lifted rule is still needed, per rule.
_VUE_IMPORT = re.compile(
    r"""^import\s+\w+\s+from\s+['"][^'"]+\.vue['"]""", re.MULTILINE
)
_RULE_EVIDENCE: dict[str, Callable[[str, str], bool]] = {
    "vue/no-v-html": lambda _path, text: re.search(r"\bv-html\b", text) is not None,
    # typescript-eslint cannot read the type of an imported single-file component.
    "@typescript-eslint/no-unsafe-argument": lambda _path, text: (
        _VUE_IMPORT.search(text) is not None
    ),
    "vue/multi-word-component-names": lambda path, _text: (
        path.endswith(".vue")
        and re.fullmatch(r"[A-Z][a-z0-9]*", PurePosixPath(path).stem) is not None
    ),
}


@dataclass(frozen=True)
class Exemption:
    """One thing an owner block allows its files, and how to recognise its use."""

    config: str
    files: tuple[str, ...]
    allows: str
    used: Callable[[str, str], bool]


def _global_use(name: str) -> Callable[[str, str], bool]:
    pattern = re.compile(rf"\b{re.escape(name)}\b")
    return lambda _path, text: pattern.search(text) is not None


def _blocks(text: str) -> list[str]:
    """Return the object literals of *text* that have a literal ``files`` list."""
    blocks: list[str] = []
    for match in _FILES.finditer(text):
        start, depth = match.start(), 0
        while start > 0 and depth >= 0:
            start -= 1
            depth += {"}": 1, "{": -1}.get(text[start], 0)
        end, depth = match.end(), 0
        while end < len(text) and depth >= 0:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        blocks.append(text[start:end])
    return blocks


def exemptions(config: str, text: str) -> list[Exemption]:
    """Return the owner exemptions an ESLint config at *config* declares."""
    found: list[Exemption] = []
    for block in _blocks(text):
        files_match = _FILES.search(block)
        files = tuple(_STRING.findall(files_match.group(1))) if files_match else ()
        for owned in _OWNED_GLOBALS.findall(block):
            found.extend(
                Exemption(config, files, f"global {name}", _global_use(name))
                for name in _STRING.findall(owned)
            )
        for rule in _RULE_OFF.findall(block):
            used = _RULE_EVIDENCE.get(rule)
            found.append(Exemption(config, files, f"rule {rule} off", used or _unknown))
        if _RE_EXPORTS.search(block):
            found.append(
                Exemption(
                    config,
                    files,
                    "re-exports",
                    lambda _path, text: _RE_EXPORT.search(text) is not None,
                )
            )
    for owned in _PACKAGE_OWNS.findall(text):
        found.extend(
            Exemption(config, ("src/**",), f"global {name}", _global_use(name))
            for name in _STRING.findall(owned)
        )
    return found


def _unknown(_path: str, _text: str) -> bool:
    return False


def exemption_problems(
    found: list[Exemption], texts: Mapping[str, str | None]
) -> list[str]:
    """Return exemptions that match no tracked file or that no matched file uses."""
    problems: list[str] = []
    for exemption in found:
        workspace = str(PurePosixPath(exemption.config).parent)
        prefix = "" if workspace == "." else f"{workspace}/"
        where = f"{exemption.config}: {exemption.allows}"
        if exemption.used is _unknown:
            problems.append(
                f"{where} for {list(exemption.files)}: no use check; add one to "
                "repo_rules.eslint_owners"
            )
            continue
        for glob in exemption.files:
            matched = {
                path: text
                for path, text in texts.items()
                if text is not None
                and path.startswith(prefix)
                and matches(path[len(prefix) :], glob)
            }
            if not matched:
                problems.append(f"{where} for {glob!r} matches no tracked file")
            elif not any(exemption.used(path, text) for path, text in matched.items()):
                problems.append(f"{where} for {glob!r} is used by none of its files")
    return problems
