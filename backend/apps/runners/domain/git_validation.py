"""Shared Git request validation for REST input and internal runner dispatch.

The argument keys each operation accepts are defined once by the realtime
contract (``GIT_OPERATION_ARGS``, which the runner enforces as well). Git
clients may send fewer: commit identity is injected by the backend from the
authenticated account and never taken from a request.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from apps.runners.domain.json_guards import is_array
from common.generated.realtime_runner import GIT_OPERATION_ARGS

#: Commit identity the service adds after validation; never client input.
SERVER_INJECTED_ARGS = frozenset({"author_name", "author_email"})
#: Argument keys a Git client may send per operation: the contract's map
#: without the server-injected identity.
GIT_ALLOWED_ARGS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        operation: keys - SERVER_INJECTED_ARGS
        for operation, keys in GIT_OPERATION_ARGS.items()
    }
)

#: Validated, normalized arguments of one Git operation.
GitArgs = dict[str, object]
#: Request arguments of one Git operation before validation.
RawArgs = Mapping[str, object]

_CONTROL_CHARS = ("\x00", "\n", "\r")
_PATCH_OPERATIONS = frozenset({"stage_patch", "unstage_patch", "discard_patch"})
_FILE_REVISION = re.compile(r"[0-9a-fA-F]{4,64}\^?")
_REVISION_TOKEN = re.compile(r"[0-9a-f]{64}|missing")
_PATCH_MAX_BYTES = 200 * 1024
_MERGE_MESSAGE_MAX = 4096
_COMMIT_MESSAGE_MAX = 10000


class GitArgumentTypeError(TypeError, ValueError):
    """An argument of the wrong JSON type; callers treat it as invalid input."""


def _has_control_chars(value: str) -> bool:
    return any(char in value for char in _CONTROL_CHARS)


def validate_repo_path(repo_path: object) -> str:
    """Return a repo path under ``/workspace`` (the runner re-validates it)."""
    if not isinstance(repo_path, str) or not repo_path.strip():
        raise ValueError("repo_path must be a non-empty string")
    cleaned = repo_path.strip()
    if _has_control_chars(cleaned):
        raise ValueError(f"Invalid repo path: {repo_path!r}")
    normalized = os.path.normpath(cleaned)
    if normalized != "/workspace" and not normalized.startswith("/workspace/"):
        raise ValueError(f"Repo path must be under /workspace: {repo_path!r}")
    if len(cleaned) > 512:
        raise ValueError("repo_path too long (max 512 chars)")
    return cleaned


def validate_branch(value: object, *, field: str = "branch") -> str:
    """Validate a branch or remote label before runner dispatch."""
    cleaned = str(value or "").strip()
    if not cleaned or len(cleaned) > 255 or _has_control_chars(cleaned):
        raise ValueError(f"Invalid {field}")
    return cleaned


def validate_commit_hash(value: object) -> str:
    """Validate a hex commit hash (full or abbreviated, min 4 chars)."""
    cleaned = str(value or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{4,64}", cleaned):
        raise ValueError("Invalid commit hash (must be 4-64 hex chars)")
    return cleaned


def validate_stash_selector(value: object) -> str:
    """Validate a stash selector (``stash@{n}``) fail-closed."""
    cleaned = str(value or "").strip()
    if not re.fullmatch(r"stash@\{\d{1,9}\}", cleaned):
        raise ValueError("Invalid stash (must be stash@{n})")
    return cleaned


def validate_file_paths(raw: object, *, operation: str) -> list[str]:
    """Validate exact repo-relative filenames without stripping whitespace."""
    if not is_array(raw) or not raw:
        raise ValueError(f"paths is required for operation {operation!r}")
    items = raw
    if len(items) > 256:
        raise ValueError("Too many paths (max 256)")
    paths: list[str] = []
    for path in items:
        if not isinstance(path, str) or not path:
            raise ValueError("paths must contain non-empty strings")
        if len(path) > 256:
            raise ValueError("path too long (max 256 chars)")
        if _has_control_chars(path):
            raise ValueError(f"Invalid path: {path!r}")
        paths.append(path)
    return paths


def _repo_file(path: object) -> str:
    """Return a file path inside the repository (no absolute, ``..`` or ``.git``)."""
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError("path is required (maximum 1024 characters)")
    if path.startswith("/") or any(part in {"..", ".git"} for part in path.split("/")):
        raise ValueError("path must be inside the repository")
    if _has_control_chars(path):
        raise ValueError("Invalid file path")
    return path


@dataclass(frozen=True)
class FileRevision:
    """A repository file and the side (index, head, worktree, commit) to read."""

    path: str
    revision: str


def validate_file_revision(path: object, revision: object = "index") -> FileRevision:
    """Validate one side of a repository file for reads and signed links."""
    checked = _repo_file(path)
    if not isinstance(revision, str) or not (
        revision in {"index", "head", "worktree"} or _FILE_REVISION.fullmatch(revision)
    ):
        raise ValueError("Invalid file revision")
    return FileRevision(checked, revision)


def _text(incoming: RawArgs, key: str) -> str:
    """Return an optional text argument, stripped (absent or empty: ``""``)."""
    return str(incoming.get(key) or "").strip()


def _required(incoming: RawArgs, key: str, operation: str) -> str:
    """Return a required text argument, stripped."""
    value = _text(incoming, key)
    if not value:
        raise ValueError(f"{key} is required for {operation}")
    return value


def _present(incoming: RawArgs, key: str) -> bool:
    """Whether an optional argument carries a value (``None``/``""`` do not)."""
    return incoming.get(key) not in (None, "")


def _int_arg(value: object, message: str) -> int:
    """Return an integer argument; anything ``int()`` refuses raises *message*."""
    if not isinstance(value, (str, bytes, int, float)):
        raise GitArgumentTypeError(message)
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(message) from exc


def _no_args(_operation: str, _incoming: RawArgs) -> GitArgs:
    return {}


def _history(_operation: str, incoming: RawArgs) -> GitArgs:
    out: GitArgs = {}
    if "history_limit" in incoming:
        message = "history_limit must be an integer (1-500)"
        limit = _int_arg(incoming["history_limit"], message)
        if limit < 1 or limit > 500:
            raise ValueError(message)
        out["history_limit"] = limit
    if "history_skip" in incoming:
        skip = _int_arg(incoming["history_skip"], "history_skip must be an integer")
        if skip < 0:
            raise ValueError("history_skip must be >= 0")
        out["history_skip"] = skip
    if _present(incoming, "branch"):
        out["branch"] = validate_branch(incoming["branch"])
    return out


def _commit_ref(operation: str, incoming: RawArgs) -> GitArgs:
    return {"commit": validate_commit_hash(_required(incoming, "commit", operation))}


def _file_content(_operation: str, incoming: RawArgs) -> GitArgs:
    side = validate_file_revision(
        incoming.get("path"), incoming.get("revision", "index")
    )
    return {"path": side.path, "revision": side.revision}


def _patch(operation: str, incoming: RawArgs) -> GitArgs:
    path = _repo_file(incoming.get("path"))
    out: GitArgs = {"path": path}
    revision_keys = ["expected_index_revision", "expected_worktree_revision"]
    if operation == "unstage_patch":
        out["old_path"] = _repo_file(incoming.get("old_path", path))
        revision_keys.append("expected_head_revision")
    patch = incoming.get("patch")
    if (
        not isinstance(patch, str)
        or not patch.startswith("@@ ")
        or len(patch.encode("utf-8")) > _PATCH_MAX_BYTES
    ):
        raise ValueError("Expected unified diff hunks (maximum 200 KiB)")
    out["patch"] = patch
    for key in revision_keys:
        value = incoming.get(key)
        if not isinstance(value, str) or not _REVISION_TOKEN.fullmatch(value):
            raise ValueError(f"Invalid {key}")
        out[key] = value
    return out


def _paths(operation: str, incoming: RawArgs) -> GitArgs:
    return {"paths": validate_file_paths(incoming.get("paths"), operation=operation)}


def _commit(_operation: str, incoming: RawArgs) -> GitArgs:
    message = str(incoming.get("message", "") or "")
    if not message.strip():
        raise ValueError("message is required for commit")
    if len(message) > _COMMIT_MESSAGE_MAX:
        raise ValueError("message too long (max 10000 chars)")
    return {"message": message}


def _remote(operation: str, incoming: RawArgs) -> GitArgs:
    out: GitArgs = {}
    if _present(incoming, "remote"):
        out["remote"] = validate_branch(incoming["remote"], field="remote")
    if operation == "pull" and _present(incoming, "branch"):
        if not _present(incoming, "remote"):
            raise ValueError("remote is required when branch is set for pull")
        out["branch"] = validate_branch(incoming["branch"])
    if operation == "push" and incoming.get("set_upstream") is not None:
        out["set_upstream"] = bool(incoming["set_upstream"])
    return out


def _branch(operation: str, incoming: RawArgs) -> GitArgs:
    return {"branch": validate_branch(_required(incoming, "branch", operation))}


def _remote_branch(operation: str, incoming: RawArgs) -> GitArgs:
    remote_ref = _required(incoming, "remote_ref", operation)
    if len(remote_ref) > 255 or _has_control_chars(remote_ref):
        raise ValueError("Invalid remote_ref")
    remote, sep, branch = remote_ref.partition("/")
    if not sep or not remote or not branch:
        raise ValueError("Invalid remote_ref")
    out: GitArgs = {"remote_ref": remote_ref}
    if _present(incoming, "local_name"):
        local = str(incoming["local_name"]).strip()
        if not local or len(local) > 255:
            raise ValueError("Invalid local_name")
        out["local_name"] = validate_branch(local, field="local_name")
    return out


def _create_branch(operation: str, incoming: RawArgs) -> GitArgs:
    out = _branch(operation, incoming)
    if _present(incoming, "start_point"):
        out["start_point"] = validate_branch(
            incoming["start_point"], field="start_point"
        )
    if incoming.get("checkout") is not None:
        out["checkout"] = bool(incoming["checkout"])
    return out


def _rename_branch(operation: str, incoming: RawArgs) -> GitArgs:
    new = _required(incoming, "new_branch", operation)
    out: GitArgs = {"new_branch": validate_branch(new, field="new_branch")}
    old = _text(incoming, "old_branch")
    if old:
        out["old_branch"] = validate_branch(old, field="old_branch")
    return out


def _merge(operation: str, incoming: RawArgs) -> GitArgs:
    key = "branch" if operation == "merge_into_current" else "target"
    out: GitArgs = {
        key: validate_branch(_required(incoming, key, operation), field=key)
    }
    if _present(incoming, "message"):
        message = str(incoming["message"])
        if len(message) > _MERGE_MESSAGE_MAX:
            raise ValueError("message too long (max 4096 chars)")
        out["message"] = message
    return out


def _stash(operation: str, incoming: RawArgs) -> GitArgs:
    return {"stash": validate_stash_selector(_required(incoming, "stash", operation))}


def _stash_branch(operation: str, incoming: RawArgs) -> GitArgs:
    stash = _required(incoming, "stash", operation)
    branch = _required(incoming, "branch", operation)
    return {
        "stash": validate_stash_selector(stash),
        "branch": validate_branch(branch),
    }


#: Validates and normalizes the arguments of one operation.
Validator = Callable[[str, RawArgs], GitArgs]

_VALIDATORS: Mapping[str, Validator] = MappingProxyType(
    {
        "list_repos": _no_args,
        "repo_snapshot": _no_args,
        "repo_history": _history,
        "working_diff": _no_args,
        "commit_details": _commit_ref,
        "file_content": _file_content,
        **dict.fromkeys(_PATCH_OPERATIONS, _patch),
        **dict.fromkeys(("stage", "unstage", "discard"), _paths),
        "commit": _commit,
        **dict.fromkeys(("fetch", "pull", "push", "sync"), _remote),
        "checkout_branch": _branch,
        "checkout_commit": _commit_ref,
        "checkout_remote_branch": _remote_branch,
        "create_branch": _create_branch,
        "rename_branch": _rename_branch,
        "delete_branch": _branch,
        "merge_into_current": _merge,
        "merge_current_into": _merge,
        "merge_abort": _no_args,
        **dict.fromkeys(("stash_apply", "stash_pop", "stash_drop"), _stash),
        "stash_branch": _stash_branch,
    }
)


def validate_git_args(operation: str, args: RawArgs | None) -> GitArgs:
    """Validate + whitelist operation args; never pass free env/argv.

    Unknown keys (``env``, ``author_*``, ``args``/``argv``, aliases
    like ``hash``/``path``/``new``/``message_b64``) raise ValueError.
    Commit identity is added by the service after validation.
    """
    incoming = dict(args or {})
    allowed = GIT_ALLOWED_ARGS.get(operation)
    validator = _VALIDATORS.get(operation)
    if allowed is None or validator is None:
        raise ValueError(f"Unknown git operation: {operation!r}")
    for key in incoming:
        if key not in allowed:
            raise ValueError(
                f"Unknown argument {key!r} for git operation {operation!r}"
            )
    return validator(operation, incoming)
