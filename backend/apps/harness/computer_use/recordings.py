"""Validated recording references and bounded subagent output."""

import posixpath
import re


def _video_markdown(recording_path: str) -> str:
    return f"\n\n![Computer use]({recording_path})"


#: Canonical workspace-internal computer-use recording directory.
_RECORDING_BASE = "/workspace/.opencuria/computeruse"

_RECORDING_PREFIX = _RECORDING_BASE + "/"

#: Safe runner run ids, mirroring
#: ``runner/src/services/sessions/desktop/process.py::_RUN_ID_RE``.
_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: Substrings that never occur in a canonical recording path.
_UNSAFE_MARKERS = ("\x00", "\n", "\r", "\\", "://")

_RECORDING_EMBED = re.compile(r"!\[Computer use\]\(([^)]+)\)")


def is_valid_recording_path(target: object) -> bool:
    """Return whether *target* is a canonical workspace-internal recording path.

    Only absolute paths under
    ``/workspace/.opencuria/computeruse/<safe run id>/...`` ending in
    ``.mp4`` are trusted (no ``..``/``.``/empty segments, no URLs, no
    other workspace paths, no backslashes/control chars). The runner
    always returns exactly such a path for ``record_start``/``record_stop``.
    """
    if not isinstance(target, str):
        return False
    candidate = target.strip()
    if any(marker in candidate for marker in _UNSAFE_MARKERS):
        return False
    if not candidate.startswith(_RECORDING_PREFIX):
        return False
    if not candidate.lower().endswith(".mp4"):
        return False
    if not _is_run_file(candidate.removeprefix(_RECORDING_PREFIX)):
        return False
    return posixpath.normpath(candidate) == candidate


def _is_run_file(rest: str) -> bool:
    """Return whether ``<run id>/<segments>`` names a file of a safe run id."""
    run_id, _, remainder = rest.partition("/")
    if not remainder or _SAFE_RUN_ID.match(run_id) is None:
        return False
    return all(segment not in ("", ".", "..") for segment in remainder.split("/"))


def append_video_to_output(output: str, recording_path: str) -> str:
    """Append the recording markdown embed when not already present."""
    marker = f"![Computer use]({recording_path})"
    if marker in (output or ""):
        return output
    return (output or "").rstrip() + _video_markdown(recording_path)


def truncate_task_output(
    output: str,
    recording_path: str | None,
    max_chars: int,
) -> tuple[str, bool]:
    """Truncate *output* for parent task cards, preserving a real video line.

    A video embed is only ever preserved/added when *recording_path* is a
    validated canonical recording path (see :func:`is_valid_recording_path`)
    that is actually present in *output* (a real, previously recorded
    session). When no recording exists (``recording_path`` is ``None``/
    empty/invalid or no marker is present), the output is truncated as
    plain text — never invented via a default path.
    """
    if recording_path and not is_valid_recording_path(recording_path):
        recording_path = None
    if recording_path:
        wanted = f"![Computer use]({recording_path})"
        if wanted not in (output or ""):
            # Preserve only a recording actually embedded in this output.
            recording_path = None
    if not recording_path:
        text = output or ""
        if len(text) <= max_chars:
            return text, False
        notice_reserve = 40
        avail = max(0, max_chars - notice_reserve)
        return text[:avail] + f"\n…[truncated {len(text)} chars total]", True
    full = append_video_to_output(output, recording_path)
    suffix = _video_markdown(recording_path)
    if full.endswith(suffix):
        text = full[: -len(suffix)].rstrip()
    else:
        marker = f"![Computer use]({recording_path})"
        idx = full.rfind(marker)
        if idx == -1:
            return full, False
        text = full[:idx].rstrip()
        suffix = full[idx:]
    if len(text) + len(suffix) <= max_chars:
        return text + suffix, False
    notice_reserve = 40
    avail = max(0, max_chars - len(suffix) - notice_reserve)
    return text[:avail] + f"\n…[truncated {len(text)} chars total]" + suffix, True


def extract_recording_path(output: str) -> str | None:
    """Return the first validated canonical recording path in *output*.

    Only absolute paths under
    ``/workspace/.opencuria/computeruse/<safe run id>/...`` ending in
    ``.mp4`` are trusted; anything else (URLs, ``/etc``, other workspace
    paths, ``..``, wrong extensions) returns ``None`` so callers never
    preserve or forward an attacker-controlled marker.
    """
    match = _RECORDING_EMBED.search(output or "")
    if match is None:
        return None
    target = match.group(1).strip()
    if not target or not is_valid_recording_path(target):
        return None
    return target
