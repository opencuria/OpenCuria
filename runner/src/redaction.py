"""Credential redaction for text the runner logs or returns.

Repository URLs and git output can carry access tokens (``https://user:token@``
or provider token prefixes). Everything that leaves the guest for logs or
replies passes through :func:`redact_credentials` first.
"""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|ghs_[A-Za-z0-9_]+|"
    r"github_pat_[A-Za-z0-9_]+|glpat-[A-Za-z0-9_-]+|x-access-token:[^@\s]+)"
)
# Userinfo (user or user:secret) of any URL scheme, keeping host and path for
# diagnostics. ``[^/@\s]+`` excluding ``/`` keeps the host when the secret
# itself contains ``@`` (``user:p@ss@host``); the second pass drops the rest.
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")
_REMAINING_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://\*\*\*@)[^/@\s]+@")


def redact_credentials(text: str) -> str:
    """Return *text* with URL userinfo and known token formats replaced."""
    if not text:
        return ""
    redacted = _TOKEN_RE.sub("***", text)
    redacted = _USERINFO_RE.sub(r"\1***@", redacted)
    return _REMAINING_USERINFO_RE.sub(r"\1", redacted)


__all__ = ["redact_credentials"]
