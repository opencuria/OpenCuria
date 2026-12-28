"""Guest-side Git command construction: environment, credentials and batches.

Every argv keeps caller input as separate elements behind fixed scripts, so
branch names, paths and messages are never shell-interpreted.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator

import structlog

from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.guest_paths import guest_temp_path
from src.services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE

from .protocol import FIELD_SEP, RECORD_SEP, GitError

logger = structlog.get_logger(__name__)

#: Name prefix of the throwaway askpass scripts in the guest's /tmp.
_ASKPASS_PREFIX = guest_temp_path("opencuria-git-askpass-")

GIT_BASE_ENV: dict[str, str] = {
    # File paths originate in the explorer/status list, never pathspec queries.
    "GIT_LITERAL_PATHSPECS": "1",
    "LANG": "C",
    "LC_ALL": "C",
    "GIT_PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_EDITOR": "true",
    "VISUAL": "true",
    "EDITOR": "true",
    # BatchMode + no prompts: network ops fail fast instead of hanging.
    # GIT_ASKPASS is injected per-operation via the throwaway askpass
    # script only when a persistent GITHUB_TOKEN exists in the
    # workspace credential file — never baked in here and never via
    # caller-provided env (the Git RPC accepts no free env).  SSH uses
    # key auth with BatchMode (no passphrases/interactive prompts), so
    # SSH_ASKPASS is deliberately never set: the PAT must never be
    # offered to an SSH prompt.
    "GIT_SSH_COMMAND": (
        "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15"
    ),
}


#: Fixed wrapper script: sources the persistent credential file (if present)
#: so GITHUB_TOKEN is inherited by git and its askpass child.  No user input
#: is ever interpolated here; git argv stays separate argv elements behind
#: ``exec "$@"``.  The conditional ``[ -f ... ]`` guard is required:
#: POSIX ``sh`` (dash) aborts a non-interactive ``. <missing>`` with exit 2,
#: which would break every git call in workspaces without credentials.
GIT_SOURCE_ENV_SCRIPT = (
    f"if [ -f {WORKSPACE_CREDENTIAL_ENV_FILE} ]; "
    f"then . {WORKSPACE_CREDENTIAL_ENV_FILE}; fi; "
)
_GIT_EXEC_WRAPPER_SCRIPT = GIT_SOURCE_ENV_SCRIPT + 'exec "$@"'
_GIT_EXEC_WRAPPER_NAME = "opencuria-git-exec"


def git_exec_wrapper_argv(argv: list[str]) -> list[str]:
    """Wrap a git argv so the persistent credential file is sourced.

    Returns ``["sh", "-c", <fixed script>, "opencuria-git-exec", *argv]``.
    The fixed script contains no caller input; user-controlled git arguments
    (branches, paths, messages) stay separate argv elements behind
    ``exec "$@"`` and are never shell-interpreted; SSH single-quote escaping
    preserves the argv boundary. The git process inherits ``GITHUB_TOKEN``
    from the sourced file (when present) without the token ever appearing in
    argv, URLs or logs.
    """
    if not argv or argv[0] != "git":
        raise ValueError("Only git argv can be wrapped")
    return ["sh", "-c", _GIT_EXEC_WRAPPER_SCRIPT, _GIT_EXEC_WRAPPER_NAME, *list(argv)]


def build_git_env(
    *,
    askpass_script: str | None = None,
) -> dict[str, str]:
    """Build the deterministic non-interactive git environment.

    Only the secure base plus optional ``GIT_ASKPASS`` pointer.  No
    caller-provided env is accepted (the Git RPC must not allow
    ``GIT_CONFIG_*``/``PATH``/token injection).  ``GITHUB_TOKEN`` is never
    placed in this mapping for QEMU; it reaches the git process via
    the sourcing wrapper (:func:`git_exec_wrapper_argv`) from the
    persistent workspace credential file.  ``SSH_ASKPASS`` is never set:
    SSH runs BatchMode key auth only, and the PAT must never answer an
    SSH/host-key/passphrase prompt.  ``gh`` CLI tokens are out of scope.
    """
    env: dict[str, str] = dict(GIT_BASE_ENV)
    if askpass_script:
        env["GIT_ASKPASS"] = askpass_script
    return env


#: Fixed body of the throwaway ``GIT_ASKPASS`` script (testable unit).
#: Answers only what Git asks for ``https://github.com`` (with
#: ``credential.useHttpPath`` a path follows the host): the username with the
#: non-interactive account name, the password with the PAT from
#: ``GITHUB_TOKEN``. The remote of a cloned repository names any server, so any
#: other host, scheme or prompt (host-key verification, SSH passphrases) yields
#: empty output with a nonzero exit. A user name that could imitate the end of
#: the host is refused: older Git versions print it as it stands in the URL.
GIT_ASKPASS_SCRIPT_BODY = (
    "answer=; rest=; "
    'case "$1" in '
    '"Username for \'https://"*) answer=x-access-token; '
    'rest=${1#"Username for \'https://"};; '
    '"Password for \'https://"*@*) answer=${GITHUB_TOKEN:-}; '
    'rest=${1#"Password for \'https://"}; '
    'case "${rest%%@*}" in *[!A-Za-z0-9._-]*) exit 1;; esac; '
    "rest=${rest#*@};; "
    "esac; "
    'case "$rest" in '
    "*@*) exit 1;; "
    '"github.com\': "|github.com/*) printf \'%s\' "$answer";; '
    "*) exit 1;; "
    "esac"
)


@contextlib.asynccontextmanager
async def github_askpass_context(
    runtime: RuntimeBackend, instance_id: str
) -> AsyncGenerator[str | None, None]:
    """Provide a throwaway ``GIT_ASKPASS`` script for the persistent PAT.

    The script lives in ``/tmp`` *inside the workspace* (outside
    ``/workspace`` so it never leaks into repos), answers GitHub
    username/password prompts, and is removed in ``finally``.  Yields the
    script path or ``None`` when no persistent token is available.

    Token availability is probed *inside the workspace only*: the persistent
    credential file (written at create/resume time).  Runner-process env and
    per-request env are deliberately ignored so the Git RPC exposes no free-env
    injection surface.  The askpass
    script reads ``GITHUB_TOKEN`` from its own process environment at
    git-prompt time — inheritance works because every git call runs behind
    the sourcing wrapper (:func:`git_exec_wrapper_argv`), which sources the
    same persistent file before ``exec``.  The token value is never
    embedded in argv, URLs, or logs.  Only ``GIT_ASKPASS`` is set (never
    ``SSH_ASKPASS``): SSH runs BatchMode key auth only.
    """
    exit_code, _ = await runtime.exec_command_wait(
        instance_id,
        command=["sh", "-c", f"test -s {WORKSPACE_CREDENTIAL_ENV_FILE}"],
        workdir="/workspace",
        max_output=PROBE_OUTPUT_LIMIT,
    )
    token_present = False
    if exit_code == 0:
        exit_code2, _ = await runtime.exec_command_wait(
            instance_id,
            command=[
                "sh",
                "-c",
                GIT_SOURCE_ENV_SCRIPT + 'test -n "${GITHUB_TOKEN:-}"',
                "opencuria-git-token-probe",
            ],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )
        token_present = exit_code2 == 0
    if not token_present:
        yield None
        return
    # The script reads GITHUB_TOKEN from its own environment (inherited from
    # the sourced credential file at exec time).  GitHub HTTPS prompts ask
    # for "Username" then "Password"; answer the non-interactive account
    # name for username and the PAT for password-like prompts only.
    # Unknown prompts exit nonzero with no output (never the token).
    create_cmd = [
        "sh",
        "-c",
        f"p=$(mktemp {_ASKPASS_PREFIX}XXXXXX.sh) && "
        "printf '%s\\n' '#!/bin/sh' "
        + _shell_quote(GIT_ASKPASS_SCRIPT_BODY)
        + ' > "$p" && chmod 700 "$p" && echo "$p"',
    ]
    exit_code, output = await runtime.exec_command_wait(
        instance_id,
        command=create_cmd,
        workdir="/workspace",
        max_output=PROBE_OUTPUT_LIMIT,
    )
    created = output.strip().splitlines()[-1].strip() if output.strip() else ""
    if exit_code != 0 or not created.startswith(_ASKPASS_PREFIX):
        # Auth degrades to plain non-interactive (fail with a clear error
        # instead of hanging on a prompt).
        yield None
        return
    try:
        yield created
    finally:
        await _remove_askpass(runtime, instance_id, created)


async def _remove_askpass(runtime: RuntimeBackend, instance_id: str, path: str) -> None:
    """Remove the askpass script; a failure must not replace the Git result.

    The script holds no secret (it reads ``GITHUB_TOKEN`` from its own
    environment), so a leftover file is logged, never raised.
    """
    try:
        await runtime.exec_command_wait(
            instance_id,
            command=["rm", "-f", path],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )
    except Exception:
        logger.warning("git_askpass_cleanup_failed", exc_info=True)


def _shell_quote(text: str) -> str:
    """Single-quote *text* for embedding in a ``sh -c`` script."""
    return "'" + text.replace("'", "'\\''") + "'"


def merge_state_probe_args(git_dir: str) -> list[str]:
    """Check operation markers in one exec after metadata containment checks.

    The script is fixed; the verified directory travels as a positional argument,
    so spaces, quotes and shell metacharacters in repository paths stay literal.
    """
    script = (
        'if test -e "$1/MERGE_HEAD"; then printf "merging\\n"; fi\n'
        'if test -e "$1/rebase-merge" || test -e "$1/rebase-apply"; '
        'then printf "rebasing\\n"; fi\n'
        'if test -e "$1/CHERRY_PICK_HEAD"; then printf "cherry_picking\\n"; fi'
    )
    return ["sh", "-c", script, "opencuria-git-state", git_dir]


def discovery_find_args(root: str = "/workspace", max_depth: int = 4) -> list[str]:
    """Return argv for ``.git`` dir discovery (prunes ``.git`` internals)."""
    return [
        "find",
        root,
        "-maxdepth",
        str(max_depth),
        "-name",
        ".git",
        "-prune",
        "-print0",
    ]


_READ_FUNCTION = r"""
oc_git_marker=$1
oc_git_read() {
    if "$@" 2>&1; then oc_git_code=0; else oc_git_code=$?; fi
    printf '\000%s:%s\000' "$oc_git_marker" "$oc_git_code"
    return "$oc_git_code"
}
"""


def head_read_argv(marker: str) -> list[str]:
    """Read branch and HEAD together, retaining each command's exit status."""
    script = (
        GIT_SOURCE_ENV_SCRIPT
        + _READ_FUNCTION
        + r"""
oc_git_read command git rev-parse --abbrev-ref HEAD || :
oc_git_read command git rev-parse HEAD || :
"""
    )
    return ["sh", "-c", script, "opencuria-git-head", marker]


def snapshot_read_argv(marker: str) -> list[str]:
    """Batch fixed read commands; keep the framing marker a literal argument.

    Output is streamed unchanged, including porcelain's NUL-delimited paths.
    Only the primary status failure stops the batch; optional reads retain
    their own exit codes. The nonce prevents repository text from impersonating
    a frame; ambiguous or incomplete framing is rejected by the parser.
    """
    ref_format = (
        f"%(refname){FIELD_SEP}%(refname:short){FIELD_SEP}"
        f"%(objectname){FIELD_SEP}%(objecttype){FIELD_SEP}"
        f"%(upstream:short){FIELD_SEP}%(upstream:track){FIELD_SEP}"
        f"%(HEAD){RECORD_SEP}"
    )
    script = (
        GIT_SOURCE_ENV_SCRIPT
        + _READ_FUNCTION
        + r"""
oc_git_read command git status --porcelain=v2 --branch \
    --untracked-files=all -z || exit 0
oc_git_read command git for-each-ref --format="$2" \
    refs/heads refs/remotes refs/tags || :
oc_git_read command git remote || :
oc_git_read command git symbolic-ref refs/remotes/origin/HEAD || :
"""
    )
    return ["sh", "-c", script, "opencuria-git-snapshot", marker, ref_format]


def parse_git_reads(
    output: str, marker: str, *, count: int, stop_on_first_error: bool = False
) -> list[tuple[int, str]]:
    """Return exact outputs/statuses, rejecting partial or ambiguous frames.

    Snapshot batches may stop after their primary read fails. HEAD batches
    always execute both optional reads, including when the branch read fails.
    """
    boundary = f"\0{marker}:"
    results: list[tuple[int, str]] = []
    cursor = 0
    while len(results) < count:
        end = output.find(boundary, cursor)
        status_end = output.find("\0", end + len(boundary)) if end >= 0 else -1
        if end < 0 or status_end < 0:
            break
        status = output[end + len(boundary) : status_end]
        if (
            not 1 <= len(status) <= 3
            or not status.isascii()
            or not status.isdecimal()
            or int(status) > 255
        ):
            break
        results.append((int(status), output[cursor:end]))
        cursor = status_end + 1
        if stop_on_first_error and len(results) == 1 and results[0][0] != 0:
            break
    expected = 1 if stop_on_first_error and results and results[0][0] != 0 else count
    if len(results) != expected or cursor != len(output):
        raise GitError("git_failed", "Invalid Git snapshot read response")
    return results
