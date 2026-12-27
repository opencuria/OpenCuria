"""Git RPC contract: operations, argument allow-list, limits and errors.

The runner stays a dumb executor: it validates and runs whitelisted Git
operations inside the workspace through argv lists, never shell strings.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeAlias

from src.generated.realtime_runner import GIT_OPERATION_ARGS
from src.runtime.diagnostics import WORKSPACE_UNREACHABLE
from src.runtime.json_values import JsonObject
from src.services.workspace_helpers import redact_credentials

#: One Git RPC answer: ``ok`` plus operation-specific JSON keys.
GitResult: TypeAlias = JsonObject
#: Operation-specific arguments of one Git RPC (checked per operation).
GitParams: TypeAlias = JsonObject

# --- protocol limits ----------------------------------------------------------

#: Max repositories discovered under ``/workspace`` (fail-closed limit).
GIT_DISCOVERY_MAX_REPOS = 64

#: History commits per page (snapshot and default history request).
GIT_HISTORY_PAGE_SIZE = 50
GIT_HISTORY_MAX_LIMIT = 500

#: Unified diff context lines.
GIT_DIFF_CONTEXT_LINES = 3

#: Per-file textual diff cap (per side-buffer truncation).
GIT_MAX_DIFF_BYTES = 200 * 1024  # 200 KiB
#: Max files with inline patch text per diff response.
GIT_MAX_DIFF_FILES_WITH_PATCH = 100
#: Inline patch text per diff response, so the reply fits one Socket.IO
#: message even when JSON escaping inflates it (later files omit patches).
GIT_MAX_DIFF_TOTAL_BYTES = 2 * 1024 * 1024

#: stderr bytes returned in structured errors (after redaction).
GIT_MAX_STDERR_BYTES = 8 * 1024

#: Output one guest git command may produce (status of huge trees, patches).
GIT_MAX_OUTPUT_BYTES = 32 * 1024 * 1024

#: Command timeouts (seconds).
GIT_READ_TIMEOUT_S = 30.0
GIT_NETWORK_TIMEOUT_S = 120.0

#: Field and record separators of formatted Git output.
FIELD_SEP = "\x1f"
RECORD_SEP = "\x1e"

_NET_OPS = frozenset({"fetch", "pull", "push", "sync", "checkout_remote_branch"})


#: The git operations the runner executes: the keys of the contract's
#: per-operation argument map (``contracts/realtime/runner.schema.json``).
GIT_OPERATIONS = tuple(GIT_OPERATION_ARGS)
#: Those that change nothing.
GIT_READ_OPERATIONS = frozenset(
    {
        "commit_details",
        "file_content",
        "list_repos",
        "repo_history",
        "repo_snapshot",
        "working_diff",
    }
)


def check_git_args_allowed(operation: str, params: Iterable[str]) -> None:
    """Reject unknown operation-specific arg keys fail-closed.

    The runner protocol is a trust boundary: keys outside the contract's
    ``GIT_OPERATION_ARGS`` raise :class:`ValueError` (surfaced as structured
    ``invalid_argument``) before any askpass/repo work. Required-shape
    validation stays in the per-operation handlers.
    """
    allowed = GIT_OPERATION_ARGS.get(operation)
    if allowed is None:
        raise ValueError(f"Unknown git operation: {operation!r}")
    for key in params:
        if key not in allowed:
            raise ValueError(
                f"Unknown argument {key!r} for git operation {operation!r}"
            )


# --- structured git errors ----------------------------------------------------


class GitError(Exception):
    """Structured git failure with a machine-readable ``code``."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.stderr = stderr


class GitArgumentError(ValueError):
    """An operation argument of the wrong JSON type (``invalid_argument``)."""


#: Git's advice when a checkout or merge would overwrite local changes.
DIRTY_WORKTREE_MARKER = "commit your changes or stash them"


def dirty_worktree_error(exit_code: int | None, output: str) -> GitError:
    """Return the structured error for a refused worktree overwrite."""
    return GitError(
        "dirty_worktree",
        "Working tree has uncommitted changes",
        exit_code=exit_code,
        stderr=output,
    )


def checkout_error(
    exit_code: int, output: str, failure: str, *extra_markers: str
) -> GitError:
    """Map a refused ref move to dirty_worktree, anything else to *failure*."""
    lowered = output.lower()
    if DIRTY_WORKTREE_MARKER in lowered or any(m in lowered for m in extra_markers):
        return dirty_worktree_error(exit_code, output)
    return GitError("git_failed", failure, exit_code=exit_code, stderr=output)


def redact_git_output(text: str) -> str:
    """Redact credential-looking material from git output/errors (bounded)."""
    redacted = redact_credentials(text)
    if len(redacted.encode("utf-8", "ignore")) > GIT_MAX_STDERR_BYTES:
        raw = redacted.encode("utf-8", "ignore")[:GIT_MAX_STDERR_BYTES]
        redacted = raw.decode("utf-8", "ignore") + "…[truncated]"
    return redacted


def git_failure(code: str, message: str) -> GitResult:
    """Return a structured failure that carries no Git output."""
    return {
        "ok": False,
        "code": code,
        "message": message,
        "stderr": "",
        "exit_code": None,
    }


def _invalid_input_code(exc: ValueError | FileNotFoundError) -> str:
    """Classify a rejected argument or path as invalid_argument or not_a_repo."""
    msg = str(exc)
    # Allow-list errors mention operation names (list_repos /
    # repo_snapshot / repo_history contain "repo") but are always
    # invalid_argument, never not_a_repo.
    if msg.startswith(("Unknown argument", "Unknown git operation")):
        return "invalid_argument"
    if "epo" in msg or not isinstance(exc, ValueError):
        return "not_a_repo"
    return "invalid_argument"


def git_error_payload(exc: BaseException) -> GitResult:
    """Convert a git failure into a JSON-serialisable error dict."""
    if isinstance(exc, GitError):
        return {
            "ok": False,
            "code": exc.code,
            "message": exc.message,
            "stderr": redact_git_output(exc.stderr),
            "exit_code": exc.exit_code,
        }
    if isinstance(exc, (ValueError, FileNotFoundError)):
        return git_failure(_invalid_input_code(exc), str(exc))
    return git_failure("git_failed", f"{type(exc).__name__}: {exc}")


def git_unreachable_payload() -> GitResult:
    """Error dict for a guest transport failure (not a git failure).

    The runtime classifies the failure (e.g. an exhausted SSH session limit);
    the backend maps the code to a retryable "workspace unavailable" answer.
    """
    return git_failure(WORKSPACE_UNREACHABLE, "Workspace connection is unavailable")


def git_timeout_for(operation: str) -> float:
    """Return the timeout budget for *operation*."""
    if operation in _NET_OPS:
        return GIT_NETWORK_TIMEOUT_S
    return GIT_READ_TIMEOUT_S
