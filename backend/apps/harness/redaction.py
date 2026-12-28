"""Secret-safe projections for provider events and permission prompts."""

from __future__ import annotations

import base64
import html
import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, quote_plus

from typing_extensions import TypeIs

#: These expressions read text of models, tools and web pages. Each character is
#: read a constant number of times: what is matched once is never given back
#: (``*+``, ``(?>...)``), and a name starts only where its word starts.
_CREDENTIAL_WORDS = (
    r"api[_-]?key|access[_-]?token|token|secret|password|passwd|credential|"
    r"private[_-]?key"
)
_CREDENTIAL_NAME = rf"""
    (?<![A-Za-z0-9_-])
    (?:
        (?:-|[0-9][A-Za-z0-9]*+[_-])*+     # what no name starts with
        (?:
            (?>[A-Za-z_][A-Za-z0-9_-]*?(?:{_CREDENTIAL_WORDS}))[A-Za-z0-9_-]*+
            |(?:authorization|{_CREDENTIAL_WORDS})(?![A-Za-z0-9_-])
        )
        |[A-Za-z0-9_-]++(?<=[_-]authorization)
    )
"""
_SECRET_ASSIGNMENT_PREFIX = re.compile(
    rf"({_CREDENTIAL_NAME}\s*+[:=]\s*+)", re.IGNORECASE | re.VERBOSE
)
_SECRET_ASSIGNMENT = re.compile(
    rf"""({_CREDENTIAL_NAME}\s*+[:=]\s*+)(?:"[^"]*"|'[^']*'|[^\s,;&|]+)""",
    re.IGNORECASE | re.VERBOSE,
)
_AUTH_HEADER = re.compile(r'(?i)(authorization:\s*bearer\s+)[^"\s,;]+')
_SECRET_OPTION = re.compile(
    r"(?i)(--(?:api[-_]?key|access[-_]?token|password|passwd|secret|"
    r"token|authorization|credential)\s+|bearer\s+|basic\s+)\S+"
)
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)[^/@\s][^/@\s:]*+:[^/@\s]++@")
_VALUE_END = re.compile(r"[\s,;&|]")
_HEADER_PLACEHOLDER = re.compile(r"CLAUDEAUTHPLACEHOLDER([0-9]+)END")
_BEARER_PREFIX_END = re.compile(r"(?i)\bauthorization\s*:\s*bearer\s*$")
_OPEN_BEARER_HEADER = re.compile(r"(?i)authorization:\s*bearer\s+\S*$")
#: Credential-key fragments that must stay buffered before their separator.
_CREDENTIAL_MARKERS = (
    "api_key",
    "api-key",
    "apikey",
    "access_token",
    "access-token",
    "authorization",
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "private_key",
    "private-key",
)
_SENSITIVE_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "authorization",
    "credential",
    "privatekey",
    "cookie",
)


def _clean_secrets(secrets: Iterable[str]) -> tuple[str, ...]:
    """Return stable, nontrivial secret strings sorted longest first."""
    return tuple(
        sorted(
            {s for s in secrets if len(s) >= 4},
            key=len,
            reverse=True,
        )
    )


def _base64_runs(secret: bytes) -> set[str]:
    """Base64 characters of *secret* that do not depend on its neighbours.

    Inside a longer encoded blob a secret starts at any of three byte
    alignments; each alignment yields one stable run of characters.
    """
    runs: set[str] = set()
    for offset in range(3):
        encoded = base64.b64encode(b"\0" * offset + secret).decode("ascii")
        start = -(-offset * 8 // 6)
        end = (offset + len(secret)) * 8 // 6
        run = encoded[start:end]
        runs.update({run, run.replace("+", "-").replace("/", "_")})
    return runs


def secret_variants(secrets: Iterable[str]) -> tuple[str, ...]:
    """Return *secrets* with the encodings a tool result may show them in.

    Base64 (standard and URL-safe, at every alignment), URL encoding and
    JSON and HTML escaping; :func:`redact_text` drops ones too short to match.
    """
    variants: set[str] = set()
    for secret in secrets:
        if not secret:
            continue
        variants.update(
            {
                secret,
                quote(secret, safe=""),
                quote(secret),
                quote_plus(secret),
                json.dumps(secret)[1:-1],
                json.dumps(secret, ensure_ascii=False)[1:-1],
                html.escape(secret),
                *_base64_runs(secret.encode()),
            }
        )
    return tuple(variants)


def strip_secrets(value: str, secrets: Iterable[str]) -> str:
    """Replace only the given secret values, leaving every other text as is."""
    text = str(value or "")
    for secret in _clean_secrets(secrets):
        text = text.replace(secret, "[redacted]")
    return text


def strip_secrets_deep(value: object, secrets: tuple[str, ...]) -> object:
    """Apply :func:`strip_secrets` to every string inside *value*."""
    if isinstance(value, str):
        return strip_secrets(value, secrets)
    if _is_mapping(value):
        return {key: strip_secrets_deep(item, secrets) for key, item in value.items()}
    if _is_sequence(value):
        items = [strip_secrets_deep(item, secrets) for item in value]
        return items if isinstance(value, list) else tuple(items)
    return value


def redact_text(value: str, secrets: Iterable[str] = ()) -> str:
    """Remove supplied credentials and common assignment/header patterns."""
    text = str(value or "")
    for secret in _clean_secrets(secrets):
        text = text.replace(secret, "[redacted]")
    headers: dict[str, str] = {}

    def hide_header(match: re.Match[str]) -> str:
        index = str(len(headers))
        headers[index] = match.group(1) + "[redacted]"
        return f"CLAUDEAUTHPLACEHOLDER{index}END"

    def show_header(match: re.Match[str]) -> str:
        return headers.get(match.group(1), match.group(0))

    text = _AUTH_HEADER.sub(hide_header, text)
    text = _SECRET_ASSIGNMENT.sub(r"\1[redacted]", text)
    text = _SECRET_OPTION.sub(r"\1[redacted]", text)
    text = _URL_CREDENTIALS.sub(r"\1[redacted]@", text)
    return _HEADER_PLACEHOLDER.sub(show_header, text) if headers else text


#: Usage counters are public numeric metadata, not credentials.
_COUNTER_KEYS = frozenset(
    {
        "tokens",
        "prompttokens",
        "completiontokens",
        "totaltokens",
        "inputtokens",
        "outputtokens",
        "maxoutputtokens",
        "cachereadinputtokens",
        "cachecreationinputtokens",
    }
)


def _is_count(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_mapping(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _is_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _numeric_counts(value: object) -> bool:
    """Return whether *value* is a number or a mapping of numbers."""
    if _is_mapping(value):
        return all(_is_count(count) for count in value.values())
    return _is_count(value)


def _redact_mapping(mapping: dict[object, object], secrets: Iterable[str]) -> object:
    safe: dict[str, object] = {}
    for key, nested in mapping.items():
        name = str(key)
        normalized = re.sub(r"[^a-z0-9]", "", name.lower())
        private = any(part in normalized for part in _SENSITIVE_KEY_PARTS)
        if normalized in _COUNTER_KEYS and _numeric_counts(nested):
            private = False
        safe[name] = (
            "[redacted]"
            if private or normalized in {"env", "environment", "environmentvariables"}
            else redact_value(nested, secrets)
        )
    return safe


def redact_value(value: object, secrets: Iterable[str] = ()) -> object:
    """Recursively sanitize user-visible event payload values."""
    if _is_mapping(value):
        return _redact_mapping(value, secrets)
    if _is_sequence(value):
        redacted = [redact_value(item, secrets) for item in value]
        return redacted if isinstance(value, list) else tuple(redacted)
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value


def redact_arguments(
    arguments: dict[str, Any], secrets: Iterable[str] = ()
) -> dict[str, Any]:
    """Return tool arguments with credential values removed recursively."""
    result = redact_value(arguments, secrets)
    return (
        {str(key): value for key, value in result.items()}
        if _is_mapping(result)
        else {}
    )


def redact_action(value: str, secrets: Iterable[str] = ()) -> str:
    """Make an action safe for a permission UI while policy uses its raw form."""
    return redact_text(value, secrets)[:2000]


def redact_title(value: str, secrets: Iterable[str] = ()) -> str:
    """Remove credentials from a human-visible permission title."""
    return redact_text(value, secrets)[:240]


def _partial_suffix(text: str, token: str, *, fold: bool = False) -> int:
    """Return the length of the longest prefix of *token* that ends *text*."""
    for size in range(min(len(token), len(text)), 0, -1):
        suffix = text[-size:].lower() if fold else text[-size:]
        if token.startswith(suffix):
            return size
    return 0


def _known_secret_cutoff(pending: str, secrets: tuple[str, ...]) -> int:
    """Hold back known secrets: complete ones anywhere, prefixes at the end."""
    cutoff = len(pending)
    for secret in secrets:
        cutoff = min(cutoff, len(pending) - _partial_suffix(pending, secret))
        start = pending.find(secret)
        if start >= 0:
            cutoff = min(cutoff, start)
    return cutoff


def _assignment_cutoff(pending: str) -> int:
    """Keep a possible secret assignment buffered until its value ends.

    The whole value is then redacted at once. The first assignment whose value
    may still grow decides; unquoted values that overlap share their end.
    """
    value_end = 0
    for match in _SECRET_ASSIGNMENT_PREFIX.finditer(pending):
        if _BEARER_PREFIX_END.search(match.group(0)):
            continue
        start = match.end()
        quote = pending[start : start + 1]
        if quote and quote in "'\"":
            if pending.find(quote, start + 1) < 0:
                return match.start()
            continue
        if start >= value_end:
            end = _VALUE_END.search(pending, start)
            if end is None:
                return match.start()
            value_end = end.start()
    return len(pending)


def _marker_cutoff(pending: str) -> int:
    """Hold back a credential-key fragment before its separator arrives.

    Single-character fragments are ambiguous and therefore withheld too.
    """
    cutoff = len(pending)
    for marker in _CREDENTIAL_MARKERS:
        cutoff = min(cutoff, len(pending) - _partial_suffix(pending, marker, fold=True))
    return cutoff


def _header_cutoff(pending: str) -> int:
    header = _OPEN_BEARER_HEADER.search(pending)
    return header.start() if header is not None else len(pending)


class StreamingRedactor:
    """Withhold a bounded tail so cross-delta credentials are never emitted."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        """Initialize a stream-local redactor from this run's auth values."""
        self._secrets = _clean_secrets(secrets)
        self._pending = ""

    @property
    def pending_text(self) -> str:
        """Return the suffix withheld until a stream boundary."""
        return self._pending

    def _safe_cutoff(self) -> int:
        """Find the earliest suffix that could grow into a credential."""
        pending = self._pending
        # Unknown auth values use a one-character suffix holdback: the next
        # delta can start an arbitrary secret. Exact known values may extend
        # this range until their prefix diverges.
        cutoff = max(0, len(pending) - 1) if self._secrets else len(pending)
        return min(
            cutoff,
            _known_secret_cutoff(pending, self._secrets),
            _assignment_cutoff(pending),
            _marker_cutoff(pending),
            _header_cutoff(pending),
        )

    def push(self, text: str, *, final: bool = False) -> str:
        """Append a delta and return only text safe to stream immediately."""
        self._pending += str(text or "")
        if final:
            raw, self._pending = self._pending, ""
            return redact_text(raw, self._secrets)
        cutoff = self._safe_cutoff()
        if cutoff <= 0:
            return ""
        raw, self._pending = self._pending[:cutoff], self._pending[cutoff:]
        return redact_text(raw, self._secrets)

    def finish(self) -> str:
        """Flush the remaining safe suffix after a block boundary."""
        raw, self._pending = self._pending, ""
        return redact_text(raw, self._secrets)


__all__ = [
    "StreamingRedactor",
    "redact_action",
    "redact_arguments",
    "redact_text",
    "redact_title",
    "redact_value",
    "secret_variants",
    "strip_secrets",
    "strip_secrets_deep",
]
