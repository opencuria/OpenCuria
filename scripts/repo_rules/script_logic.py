"""Whether a TypeScript, JavaScript or Vue module holds logic worth a test.

The test layout rule asks for a test file next to every module "with logic":
at least one function, method or component with a non-trivial body. Modules
with only types, interfaces and constant data need none. The check works on
Prettier-formatted sources without a parser:

1. comments, string and template literal contents and regular expression
   literals are blanked, so their text cannot look like code;
2. type-only declarations (``interface``, ``type`` aliases, ``declare``
   statements) are dropped, so function types do not count as functions;
3. what is left holds logic when it has a ``function``, an arrow function or a
   method shorthand whose body is not empty, and whose arrow body is more than
   one literal or name (``() => null``, ``(): void => undefined``).

A Vue single-file component holds logic when its script does, or when its
template branches, loops, binds a model or handles events.
"""

from __future__ import annotations

import re
from collections.abc import Callable

# Characters after which a slash starts a regular expression, not a division
# (``<`` and ``}`` stay out: JSX closes tags with ``</`` and text after ``{x}``).
_REGEX_AFTER = frozenset("(,=:[!&|?{;+-*%~^")
_REGEX_AFTER_WORDS = frozenset({"return", "typeof", "case", "in", "of", "void"})
_CLOSERS = {"(": ")", "[": "]", "{": "}"}

_TYPE_ALIAS = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?:declare[ \t]+)?type[ \t]+[A-Za-z_$][\w$]*",
    re.MULTILINE,
)
_INTERFACE = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?:declare[ \t]+)?interface[ \t]+[A-Za-z_$]", re.MULTILINE
)
_DECLARE = re.compile(r"^[ \t]*(?:export[ \t]+)?declare[ \t]+", re.MULTILINE)
# Lines that continue a type alias Prettier broke over several lines.
_TYPE_CONTINUATION = ("|", "&", "?", ":", "=>", ".", "extends", ">")

_NOT_METHODS = frozenset({
    "if", "for", "while", "switch", "catch", "with", "function", "return",
    "typeof", "await", "yield", "new", "delete", "void", "in", "of", "do",
    "else", "try", "finally",
})  # fmt: skip
_METHOD_AFTER = frozenset("{};,*")
_MODIFIERS = frozenset({
    "async", "static", "get", "set", "public", "private", "protected",
    "override", "readonly", "abstract",
})  # fmt: skip
# An arrow body that only names a value or type: ``null``, ``x.y``, ``""``,
# ``[]``, ``({})``, ``void``, ``Promise<void>`` (function types in annotations,
# also ``const f: () => T = ...``).
_TRIVIAL_ARROW_BODY = re.compile(
    r"\s*(?:[\w$.]+(?:<[\w$.,\s<>\[\]|&]*>)?(?:\[\])*|\"\"|''|``|\[\s*\]"
    r"|\(\s*\{\s*\}\s*\))\s*(?:[,;)\]}\n]|=(?![=>])|$)"
)

_SCRIPT_BLOCK = re.compile(r"<script\b[^>]*>(.*?)</script>", re.DOTALL)
_TEMPLATE_BLOCK = re.compile(r"<template\b[^>]*>(.*)</template>", re.DOTALL)
_TEMPLATE_LOGIC = re.compile(
    r"\s(?:v-if|v-else-if|v-for|v-show|v-model(?:[:.][\w.-]+)?|v-on:[\w.-]+|@[\w.:-]+)="
)


def blank_literals(source: str) -> str:
    """Return *source* with comments, literal contents and regexes blanked.

    Line breaks stay where they were. String literals keep their quotes with
    nothing inside; a quote left open ends at the line break (JSX text such as
    ``Don't`` must not swallow the rest of the file).
    """
    return _Blanker(source).run()


class _Blanker:
    def __init__(self, source: str) -> None:
        self.source = source
        self.index = 0
        self.out: list[str] = []

    def run(self) -> str:
        while self.index < len(self.source):
            self._step()
        return "".join(self.out)

    def _step(self) -> None:
        char = self.source[self.index]
        pair = self.source[self.index : self.index + 2]
        if pair == "//":
            self._skip_until("\n", keep_end=True)
        elif pair == "/*":
            self._skip_block_comment()
        elif char in "'\"":
            self._skip_string(char)
        elif char == "`":
            self.index = self._skip_template(self.index + 1)
            self.out.append("``")
        elif char == "/" and self._regex_allowed():
            self._skip_regex()
        else:
            self.out.append(char)
            self.index += 1

    def _skip_until(self, end: str, *, keep_end: bool) -> None:
        stop = self.source.find(end, self.index)
        stop = len(self.source) if stop < 0 else stop
        self.index = stop if keep_end else stop + len(end)

    def _skip_block_comment(self) -> None:
        stop = self.source.find("*/", self.index + 2)
        stop = len(self.source) if stop < 0 else stop + 2
        self.out.append("\n" * self.source.count("\n", self.index, stop))
        self.index = stop

    def _skip_string(self, quote: str) -> None:
        index = self.index + 1
        while index < len(self.source) and self.source[index] not in (quote, "\n"):
            index += 2 if self.source[index] == "\\" else 1
        if index < len(self.source) and self.source[index] == quote:
            index += 1
        self.out.append(quote * 2)
        self.index = index

    def _skip_template(self, index: int) -> int:
        """Return the index after the template literal that starts before *index*."""
        while index < len(self.source):
            char = self.source[index]
            if char == "\\":
                index += 2
            elif char == "`":
                return index + 1
            elif self.source.startswith("${", index):
                index = self._skip_braces(index + 2)
            else:
                if char == "\n":
                    self.out.append("\n")
                index += 1
        return index

    def _skip_braces(self, index: int) -> int:
        """Return the index after the ``}`` that closes an interpolation."""
        depth = 1
        while index < len(self.source) and depth:
            char = self.source[index]
            if char == "`":
                index = self._skip_template(index + 1)
                continue
            depth += {"{": 1, "}": -1}.get(char, 0)
            index += 1
        return index

    def _regex_allowed(self) -> bool:
        following = self.source[self.index + 1 : self.index + 2]
        if following in ("", ">", "\n", " "):
            return False
        before = self._tail().rstrip(" \t")
        if not before or before[-1] in _REGEX_AFTER or before.endswith("\n"):
            return True
        word = re.search(r"[\w$]+$", before)
        return word is not None and word.group() in _REGEX_AFTER_WORDS

    def _tail(self) -> str:
        """Return the end of the output so far, enough to see the last word."""
        return "".join(self.out[-24:])

    def _skip_regex(self) -> None:
        index = self.index + 1
        in_class = False
        while index < len(self.source) and self.source[index] != "\n":
            char = self.source[index]
            if char == "\\":
                index += 2
                continue
            if char == "/" and not in_class:
                break
            in_class = (in_class or char == "[") and char != "]"
            index += 1
        self.out.append('""')
        self.index = index + 1 if index < len(self.source) else index


def drop_type_declarations(code: str) -> str:
    """Return blanked *code* without interfaces, type aliases and declarations."""
    for pattern, end in (
        (_INTERFACE, _end_of_block),
        (_TYPE_ALIAS, _end_of_type_alias),
        (_DECLARE, _end_of_declaration),
    ):
        code = _drop_all(code, pattern, end)
    return code


def _drop_all(
    code: str, pattern: re.Pattern[str], end_of: Callable[[str, int], int]
) -> str:
    pieces: list[str] = []
    index = 0
    while (match := pattern.search(code, index)) is not None:
        stop = end_of(code, match.end())
        newlines = "\n" * code.count("\n", match.start(), stop)
        pieces.extend((code[index : match.start()], newlines))
        index = stop
    pieces.append(code[index:])
    return "".join(pieces)


def _matching(code: str, index: int) -> int:
    """Return the index after the bracket that closes the one at *index*."""
    stack = [_CLOSERS[code[index]]]
    index += 1
    while index < len(code) and stack:
        char = code[index]
        if char in _CLOSERS:
            stack.append(_CLOSERS[char])
        elif char == stack[-1]:
            stack.pop()
        index += 1
    return index


def _end_of_block(code: str, index: int) -> int:
    start = code.find("{", index)
    return len(code) if start < 0 else _matching(code, start)


def _end_of_declaration(code: str, index: int) -> int:
    line_end = code.find("\n", index)
    line_end = len(code) if line_end < 0 else line_end
    start = code.find("{", index, line_end)
    return line_end if start < 0 else _matching(code, start)


def _end_of_type_alias(code: str, index: int) -> int:
    """Return where a type alias ends: ``;`` or a final line break at depth 0."""
    depth = 0
    seen_value = False
    while index < len(code):
        char = code[index]
        if code.startswith("=>", index):
            index += 2
            continue
        if char in "([{<":
            depth += 1
        elif char in ")]}>":
            depth -= 1
        elif depth <= 0 and char == ";":
            return index + 1
        elif depth <= 0 and char == "\n" and seen_value and _alias_ends(code, index):
            return index
        seen_value = seen_value or (char not in " \t\n=" and depth <= 0)
        index += 1
    return index


def _alias_ends(code: str, newline: int) -> bool:
    following = code[newline + 1 :].lstrip()
    return not following.startswith(_TYPE_CONTINUATION)


def script_has_logic(source: str) -> bool:
    """Return whether a TS/JS module defines a function with a non-trivial body."""
    code = drop_type_declarations(blank_literals(source))
    return any(_body_is_logic(code, start) for start in _function_bodies(code))


def _function_bodies(code: str) -> list[int]:
    """Return where the bodies of functions, arrows and methods start."""
    starts: list[int] = []
    for match in re.finditer(r"\bfunction\b", code):
        params = code.find("(", match.end())
        if params >= 0:
            starts.extend(_after_signature(code, params))
    starts.extend(_skip_space(code, match.end()) for match in re.finditer(r"=>", code))
    for match in re.finditer(r"([A-Za-z_$][\w$]*)\s*(?:<[^()]*>)?\s*\(", code):
        if _is_method(code, match):
            starts.extend(_after_signature(code, match.end() - 1))
    return starts


def _after_signature(code: str, params: int) -> list[int]:
    """Return the body start after a parameter list and optional return type."""
    index = _matching(code, params)
    rest = code[index:]
    match = re.match(r"\s*(?::[^{;=]*)?\{", rest)
    return [index + match.end() - 1] if match else []


def _is_method(code: str, match: re.Match[str]) -> bool:
    name = match.group(1)
    if name in _NOT_METHODS or name in _MODIFIERS:
        return False
    before = code[: match.start()].rstrip()
    while (word := re.search(r"([\w$]+)$", before)) and word.group(1) in _MODIFIERS:
        before = before[: word.start()].rstrip()
    return not before or before[-1] in _METHOD_AFTER or before.endswith("\n")


def _skip_space(code: str, index: int) -> int:
    while index < len(code) and code[index] in " \t\n":
        index += 1
    return index


def _body_is_logic(code: str, start: int) -> bool:
    if start >= len(code):
        return False
    if code[start] == "{":
        return bool(code[start + 1 : _matching(code, start) - 1].strip())
    return _TRIVIAL_ARROW_BODY.match(code, start) is None


# Code that decides or repeats: control statements, conditional and logical
# operators (``?`` except an optional member's ``?:``), array iteration, a
# clamp (``Math.min``/``Math.max``) and a lookup by a computed key
# (``TONES[kind]``; not ``list[0]``, ``obj["key"]`` or an array type ``T[]``).
_BRANCH = re.compile(
    r"\b(?:if|else|switch|case|for|while|do|try|catch)\b|&&|\|\||\?(?!:)"
    r"|\.(?:map|flatMap|filter|reduce|forEach|some|every|find|findIndex|sort)\("
    r"|\bMath\.(?:min|max)\("
    r"|[\w$)\]]\[(?!\s*(?:\d|['\"`]|\]))"
)


def script_branches(source: str) -> bool:
    """Return whether a TS/JS module branches or loops anywhere outside types.

    A default parameter value does not count: it fills a value, it decides
    nothing a test of the module could tell apart from restating it.
    """
    code = drop_type_declarations(blank_literals(source))
    return _BRANCH.search(code) is not None


def vue_has_logic(source: str) -> bool:
    """Return whether a single-file component's script or template holds logic."""
    if any(script_has_logic(block) for block in _SCRIPT_BLOCK.findall(source)):
        return True
    template = _TEMPLATE_BLOCK.search(source)
    return (
        template is not None and _TEMPLATE_LOGIC.search(template.group(1)) is not None
    )


def has_logic(path: str, source: str) -> bool:
    """Return whether the module at *path* holds logic (Vue, TS or JS)."""
    if path.endswith(".vue"):
        return vue_has_logic(source)
    return script_has_logic(source)
