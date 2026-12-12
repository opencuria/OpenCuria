"""Every tsconfig keeps the strictest options (SPEC 3).

``tsconfig.strictest.json`` holds the shared options, with every flag that
``strict`` implies written out: a package base listed before it in an
``extends`` array (``@vue/tsconfig``, ``expo/tsconfig.base``) could otherwise
switch one off. TypeScript applies ``extends`` entries in order, the last one
wins, and a config's own ``compilerOptions`` win over all of them. So:

- every tracked tsconfig that compiles files reaches ``tsconfig.strictest.json``
  through the last entry of its ``extends`` (and so on along the chain);
- no tsconfig sets one of the strictest options to another value;
- npm scripts that run ``tsc``/``vue-tsc`` pass no compiler option on the
  command line (only the project to build and ``--noEmit``).
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any, cast

from repo_rules.scope import in_scope

STRICTEST = "tsconfig.strictest.json"
#: The flags ``strict`` turns on (TypeScript 5.9); strictest sets each itself.
STRICT_FAMILY = (
    "alwaysStrict",
    "noImplicitAny",
    "noImplicitThis",
    "strictBindCallApply",
    "strictBuiltinIteratorReturn",
    "strictFunctionTypes",
    "strictNullChecks",
    "strictPropertyInitialization",
    "useUnknownInCatchVariables",
)
#: The command-line flags a type-check script may pass to tsc or vue-tsc.
TSC_FLAGS = frozenset({"--noEmit", "-p", "--project", "-b", "--build"})
_TSCONFIG = re.compile(r"(?:^|/)tsconfig[\w.-]*\.json$")
_TSC = frozenset({"tsc", "vue-tsc"})
_TRAILING_COMMA = re.compile(r"\s*[}\]]")


def _string_end(text: str, start: int) -> int:
    """Return the index after the JSON string that starts at *start*."""
    index = start + 1
    while index < len(text) and text[index] != '"':
        index += 2 if text[index] == "\\" else 1
    return index + 1


def _without_comments(text: str) -> str:
    kept: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == '"':
            end = _string_end(text, index)
            kept.append(text[index:end])
        elif text.startswith("//", index):
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = len(text) if end < 0 else end + 2
        else:
            end = index + 1
            kept.append(text[index])
        index = end
    return "".join(kept)


def _without_trailing_commas(text: str) -> str:
    kept: list[str] = []
    index = 0
    while index < len(text):
        end = _string_end(text, index) if text[index] == '"' else index + 1
        trailing = text[index] == "," and _TRAILING_COMMA.match(text, end)
        if not trailing:
            kept.append(text[index:end])
        index = end
    return "".join(kept)


def parse_jsonc(text: str) -> dict[str, Any]:
    """Parse a tsconfig: JSON with comments and trailing commas."""
    value: object = json.loads(_without_trailing_commas(_without_comments(text)))
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _options(config: Mapping[str, Any]) -> dict[str, object]:
    options: object = config.get("compilerOptions")
    return cast("dict[str, object]", options) if isinstance(options, dict) else {}


def _last_extends(path: str, config: Mapping[str, Any]) -> str | None:
    """Return the tracked path the last ``extends`` entry names (None: a package)."""
    extends: object = config.get("extends")
    entries = cast("list[object]", extends) if isinstance(extends, list) else [extends]
    last = entries[-1] if entries else None
    if not isinstance(last, str) or not last.startswith(("./", "../")):
        return None
    parts: list[str] = []
    for part in (PurePosixPath(path).parent / last).parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    target = "/".join(parts)
    return target if target.endswith(".json") else f"{target}.json"


def _compiles_files(config: Mapping[str, Any]) -> bool:
    """Whether a tsconfig compiles anything (a ``"files": []`` solution does not)."""
    return "include" in config or config.get("files") != []


def _reaches(path: str, configs: Mapping[str, Mapping[str, Any]]) -> bool:
    seen: set[str] = set()
    current: str | None = path
    while current is not None and current not in seen:
        if current == STRICTEST:
            return True
        seen.add(current)
        config = configs.get(current)
        current = None if config is None else _last_extends(current, config)
    return False


def _strictest_problems(strictest: Mapping[str, object]) -> list[str]:
    problems = [
        f"{STRICTEST}: {flag} must be true (a base listed before it could turn it off)"
        for flag in STRICT_FAMILY
        if strictest.get(flag) is not True
    ]
    if strictest.get("strict") is not True:
        problems.append(f"{STRICTEST}: strict must be true")
    return problems


def tsconfig_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return the tsconfigs that miss or override the strictest options.

    *texts* maps tracked repository paths to their contents.
    """
    configs = {
        path: parse_jsonc(text)
        for path, text in texts.items()
        if text is not None and _TSCONFIG.search(path) and in_scope(path)
    }
    if STRICTEST not in configs:
        return [f"{STRICTEST} is missing"]
    strictest = _options(configs[STRICTEST])
    problems = _strictest_problems(strictest)
    for path, config in sorted(configs.items()):
        if path == STRICTEST:
            continue
        problems.extend(
            f"{path}: {key} {value!r} overrides {STRICTEST} ({strictest[key]!r})"
            for key, value in _options(config).items()
            if key in strictest and value != strictest[key]
        )
        if _compiles_files(config) and not _reaches(path, configs):
            problems.append(
                f"{path}: the last entry of extends must lead to {STRICTEST} "
                "(TypeScript applies extends in order; the last one wins)"
            )
    return problems


def _commands(script: str) -> Iterable[list[str]]:
    """Yield the argument lists of a script's commands (split at && ; |)."""
    for command in re.split(r"&&|\|\||[;|]", script):
        words = shlex.split(command)
        if words[:1] == ["npx"]:
            words = words[1:]
        if words:
            yield words


def script_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return npm scripts that pass compiler options to tsc or vue-tsc."""
    problems: list[str] = []
    for path, text in sorted(texts.items()):
        if text is None or PurePosixPath(path).name != "package.json":
            continue
        scripts: object = parse_jsonc(text).get("scripts")
        if not isinstance(scripts, dict):
            continue
        for name, script in sorted(cast("dict[str, object]", scripts).items()):
            for words in _commands(str(script)):
                problems.extend(
                    f"{path}: script {name!r} passes {flag} to {words[0]}; "
                    "compiler options belong in a tsconfig"
                    for flag in words[1:]
                    if words[0] in _TSC
                    and flag.startswith("-")
                    and flag.partition("=")[0] not in TSC_FLAGS
                )
    return problems
