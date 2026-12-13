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

A tsconfig is any tracked file TypeScript may read as one, whatever its name:
``tsconfig*.json``, every ``.json`` with top-level ``compilerOptions``, and
each tracked file a tsconfig's ``references`` or ``extends`` or an npm
script's ``-p``/``--project``/``-b``/``--build`` names (followed transitively).
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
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
_PROJECT_FLAGS = frozenset({"-p", "--project"})
_BUILD_FLAGS = frozenset({"-b", "--build"})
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


def _config_path(folder: PurePosixPath, target: str, *, extends: bool) -> str:
    """Return the repository path of the config *target* names from *folder*.

    ``extends`` adds ``.json`` to a path without it; ``references``, ``-p`` and
    ``-b`` name a config file or a folder that holds a ``tsconfig.json``.
    """
    parts: list[str] = []
    for part in (folder / target).parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    path = "/".join(parts)
    if path.endswith(".json"):
        return path
    if extends:
        return f"{path}.json"
    return f"{path}/tsconfig.json" if path else "tsconfig.json"


def _extends(path: str, config: Mapping[str, Any]) -> list[str | None]:
    """Return the tracked paths the ``extends`` entries name (None: a package)."""
    extends: object = config.get("extends")
    entries = cast("list[object]", extends) if isinstance(extends, list) else [extends]
    return [
        _config_path(PurePosixPath(path).parent, entry, extends=True)
        if isinstance(entry, str) and entry.startswith(("./", "../"))
        else None
        for entry in entries
        if entry is not None
    ]


def _last_extends(path: str, config: Mapping[str, Any]) -> str | None:
    """Return the tracked path the last ``extends`` entry names (None: a package)."""
    entries = _extends(path, config)
    return entries[-1] if entries else None


def _references(path: str, config: Mapping[str, Any]) -> list[str]:
    """Return the configs a solution's ``references`` name."""
    references: object = config.get("references")
    if not isinstance(references, list):
        return []
    folder = PurePosixPath(path).parent
    targets: list[str] = []
    for reference in cast("list[object]", references):
        target = (
            cast("dict[str, object]", reference).get("path")
            if isinstance(reference, dict)
            else None
        )
        if isinstance(target, str):
            targets.append(_config_path(folder, target, extends=False))
    return targets


def _keyed(path: str, text: str) -> bool:
    """Whether a tracked ``.json`` file holds top-level ``compilerOptions``."""
    if not path.endswith(".json") or '"compilerOptions"' not in text:
        return False
    try:
        return "compilerOptions" in parse_jsonc(text)
    except ValueError:
        return False


def _configs(texts: Mapping[str, str | None]) -> dict[str, dict[str, Any]]:
    """Return every tracked file TypeScript may read as a tsconfig, parsed."""
    pending = sorted(
        {
            path
            for path, text in texts.items()
            if text is not None and (_TSCONFIG.search(path) or _keyed(path, text))
        }
        | set(_script_configs(texts))
    )
    configs: dict[str, dict[str, Any]] = {}
    while pending:
        path = pending.pop()
        text = texts.get(path)
        if path in configs or text is None or not in_scope(path):
            continue
        config = parse_jsonc(text)
        configs[path] = config
        pending.extend(
            target
            for target in (*_extends(path, config), *_references(path, config))
            if target is not None
        )
    return configs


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
    configs = _configs(texts)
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


def _tsc_commands(
    texts: Mapping[str, str | None],
) -> Iterable[tuple[str, str, list[str]]]:
    """Yield package.json path, script name and words of each tsc/vue-tsc command."""
    for path, text in sorted(texts.items()):
        if text is None or PurePosixPath(path).name != "package.json":
            continue
        scripts: object = parse_jsonc(text).get("scripts")
        if not isinstance(scripts, dict):
            continue
        for name, script in sorted(cast("dict[str, object]", scripts).items()):
            for words in _commands(str(script)):
                if words[0] in _TSC:
                    yield path, name, words


def _named_projects(words: Sequence[str]) -> list[str]:
    """Return the projects a tsc/vue-tsc command names with -p or -b."""
    named: list[str] = []
    build = expect = False
    for word in words[1:]:
        flag, equals, value = word.partition("=")
        if expect:
            named.append(word)
            expect = False
        elif flag in _PROJECT_FLAGS:
            named.extend([value] if equals else [])
            expect = not equals
        elif flag in _BUILD_FLAGS:
            build = True
        elif build and not word.startswith("-"):
            named.append(word)
    return named


def _script_configs(texts: Mapping[str, str | None]) -> Iterable[str]:
    """Yield the configs npm scripts hand to tsc or vue-tsc."""
    for path, _, words in _tsc_commands(texts):
        folder = PurePosixPath(path).parent
        for project in _named_projects(words):
            yield _config_path(folder, project, extends=False)


def script_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return npm scripts that pass compiler options to tsc or vue-tsc."""
    return [
        f"{path}: script {name!r} passes {flag} to {words[0]}; "
        "compiler options belong in a tsconfig"
        for path, name, words in _tsc_commands(texts)
        for flag in words[1:]
        if flag.startswith("-") and flag.partition("=")[0] not in TSC_FLAGS
    ]
