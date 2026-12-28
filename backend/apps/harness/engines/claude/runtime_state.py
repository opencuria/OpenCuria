"""Materialize private, session-scoped Claude CLI state and launch options."""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, cast

from claude_agent_sdk.types import SystemPromptPreset

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    WorkspaceAccessor,
    validate_harness_env,
)
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.skill_trees import (
    BlobLoader,
    SkillFolder,
    SkillRoot,
    SkillTreeError,
    sync_skill_folders,
)
from apps.harness.tools.skill import load_skill_blobs
from apps.plugins.services.skill_documents import (
    SkillDocumentLike,
    SkillPackage,
    as_skill_package,
    parse_skill_markdown,
    render_skill_markdown,
    skill_identifier,
)

MANAGED_STATE_PREFIX = f"{HARNESS_WORKSPACE_ROOT}/.opencuria/harness/claude/"
AUTH_ENV_KEYS = frozenset({"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"})
MAX_SKILL_COUNT = 128
MAX_SKILL_BODY_BYTES = 64 * 1024
#: Bytes of all selected skill folders (SKILL.md and files) of one turn.
MAX_SKILL_TREE_BYTES = 64 * 1024 * 1024
MAX_MANAGED_FILE_BYTES = 64 * 1024 * 1024
#: What the transcripts of a conversation and its subagents may take together to be
#: restored. It keeps each of their files within the managed bound.
MAX_RESTORED_TRANSCRIPT_BYTES = MAX_MANAGED_FILE_BYTES
MAX_MANAGED_PROMPT_BYTES = 256 * 1024
# ``engine_state`` key holding the CLI's cumulative cost after the last turn.
CLI_TOTAL_COST_KEY = "cli_total_cost_usd"

# Keep content off argv, environment variables, and runner logs. Paths and this
# constant script are the only command arguments; file bytes travel on stdin.
_SAFE_MKDIR_SCRIPT = """
import os
import sys

root = os.path.abspath(sys.argv[1])
path = os.path.abspath(sys.argv[2])
if os.path.commonpath((root, path)) != root:
    raise SystemExit(2)
flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def restrict(parent, name, child):
    try:
        os.fchmod(child, 0o700)
    except PermissionError:
        # Cygwin (Windows guests) refuses fchmod on directory descriptors; set
        # the mode through the parent instead. On noacl mounts such as
        # /workspace the mode is not stored and Windows ACLs govern access.
        if sys.platform != "cygwin":
            raise
        os.chmod(name, 0o700, dir_fd=parent, follow_symlinks=False)


def enter(parent, name):
    try:
        return os.open(name, flags, dir_fd=parent)
    except FileNotFoundError:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        return os.open(name, flags, dir_fd=parent)


fd = os.open(os.sep, flags)
try:
    parts = root.lstrip(os.sep).split(os.sep)
    for index, part in enumerate(parts):
        child = enter(fd, part)
        if index == len(parts) - 1:
            restrict(fd, part, child)
        os.close(fd)
        fd = child
    relative = os.path.relpath(path, root)
    if relative != ".":
        for part in relative.split(os.sep):
            child = enter(fd, part)
            restrict(fd, part, child)
            os.close(fd)
            fd = child
finally:
    os.close(fd)
"""

_SAFE_WRITE_SCRIPT = """
import os
import sys
import uuid

root = os.path.abspath(sys.argv[1])
target = os.path.abspath(sys.argv[2])
mode = int(sys.argv[3], 8)
if os.path.commonpath((root, target)) != root or target == root:
    raise SystemExit(2)
limit = int(sys.argv[4])
parent = os.path.dirname(target)
leaf = os.path.basename(target)
flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
fd = os.open(os.sep, flags)
for part in parent.lstrip(os.sep).split(os.sep):
    if not part:
        continue
    child = os.open(part, flags, dir_fd=fd)
    os.close(fd)
    fd = child
if not leaf or leaf in (".", ".."):
    raise SystemExit(2)
tmp = ".opencuria-" + uuid.uuid4().hex + ".tmp"
file_fd = os.open(
    tmp,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
    0o600,
    dir_fd=fd,
)
count = 0
try:
    while True:
        block = sys.stdin.buffer.read(65536)
        if not block:
            break
        count += len(block)
        if count > limit:
            raise SystemExit(4)
        view = memoryview(block)
        while view:
            written = os.write(file_fd, view)
            view = view[written:]
    os.fchmod(file_fd, mode)
    os.fsync(file_fd)
    os.close(file_fd)
    file_fd = -1
    # replace affects a symlink leaf itself, never its target.
    os.replace(tmp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)
finally:
    if file_fd >= 0:
        os.close(file_fd)
    try:
        os.unlink(tmp, dir_fd=fd)
    except FileNotFoundError:
        pass
    os.close(fd)
"""

_SAFE_REMOVE_TREE_SCRIPT = """
import os
import stat
import sys

root = os.path.abspath(sys.argv[1])
target = os.path.abspath(sys.argv[2])
if os.path.commonpath((root, target)) != root or target == root:
    raise SystemExit(2)
flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
fd = os.open(os.sep, flags)
parent = os.path.dirname(target)
leaf = os.path.basename(target)
for part in parent.lstrip(os.sep).split(os.sep):
    if not part:
        continue
    child = os.open(part, flags, dir_fd=fd)
    os.close(fd)
    fd = child
try:
    info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
except FileNotFoundError:
    os.close(fd)
    raise SystemExit(0)
if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
    raise SystemExit(3)
tree = os.open(leaf, flags, dir_fd=fd)
def walk(directory, remove):
    # A first pass (remove=False) refuses any symlink before anything is deleted.
    for name in os.listdir(directory):
        item = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if stat.S_ISLNK(item.st_mode):
            raise SystemExit(3)
        if stat.S_ISDIR(item.st_mode):
            child = os.open(name, flags, dir_fd=directory)
            walk(child, remove)
            os.close(child)
            if remove:
                os.rmdir(name, dir_fd=directory)
        elif remove:
            os.unlink(name, dir_fd=directory)
walk(tree, False)
walk(tree, True)
os.close(tree)
os.rmdir(leaf, dir_fd=fd)
os.close(fd)
"""


def validate_claude_skills(skills: object) -> list[SkillPackage]:
    """Validate all selected Claude skills before managed writes begin.

    Skills are run options from stored session settings, so their shape is
    checked here, not assumed: SKILL.md texts or folders, bounded in count,
    instruction size and folder size.
    """
    if not isinstance(skills, list | tuple):
        raise TypeError("Claude skills must be a list")
    packages: list[SkillPackage] = []
    items = list(cast("Sequence[object]", skills))
    if len(items) > MAX_SKILL_COUNT:
        raise ValueError("Claude skill count exceeds the managed limit")
    total = 0
    for item in items:
        if not isinstance(item, str | SkillPackage):
            raise TypeError("Claude skills must be SKILL.md texts or folders")
        package = as_skill_package(item)
        try:
            body_bytes = package.markdown.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Claude skill body is not valid UTF-8 text") from None
        if len(body_bytes) > MAX_SKILL_BODY_BYTES:
            raise ValueError("Claude skill body exceeds the managed size limit")
        total += package.size
        if total > MAX_SKILL_TREE_BYTES:
            raise ValueError("Claude skill folders exceed the managed size limit")
        packages.append(package)
    return packages


@dataclass(frozen=True)
class CliLaunch:
    """What one Claude CLI process runs: binary, prompt, model and session."""

    binary: str
    prompt_path: str
    model: str
    effort: str
    permission_mode: str
    native_tools: list[str]
    #: Transcript to resume ("" starts *fresh_session_id* instead).
    external_session_id: str
    fresh_session_id: str
    has_session_store: bool
    #: In-process MCP servers, by name.
    mcp_servers: tuple[str, ...]
    plugin_dir: str | None = None
    settings_path: str | None = None


def _skill_folders(packages: list[SkillPackage]) -> list[SkillFolder]:
    """Name each non-empty skill's folder after its frontmatter name (unique).

    The folder carries the skill's frontmatter name, so the name Claude Code
    invokes matches the selected names exactly.
    """
    folders: list[SkillFolder] = []
    used: set[str] = set()
    for index, package in enumerate(packages):
        if not package.markdown.strip():
            continue
        document = parse_skill_markdown(package.markdown)
        name = (
            skill_identifier(document.name)
            if document.name
            else f"opencuria-skill-{index + 1:03d}"
        )
        base, suffix = name, 2
        while name in used:
            name = f"{base[:60]}-{suffix}"
            suffix += 1
        used.add(name)
        markdown = package.markdown.strip()
        if document.name != name:
            markdown = render_skill_markdown(
                identifier=name,
                description=document.description or "OpenCuria selected skill",
                body=document.body,
            ).strip()
        folders.append(
            SkillFolder(name, SkillPackage(markdown=markdown, files=package.files))
        )
    return folders


class ClaudeRuntimeState:
    """Own managed CLI files, environment, and deterministic launch settings."""

    def __init__(
        self,
        *,
        accessor: WorkspaceAccessor,
        auth_env: dict[str, str],
        root: str,
        sdk_version: str,
    ) -> None:
        self.accessor = accessor
        self.auth_env = auth_env
        self.root = root.rstrip("/")
        self.sdk_version = sdk_version

    def _validate_managed_path(self, path: str, *, allow_root: bool = False) -> str:
        """Require an absolute, normalized path below the managed state root."""
        if not path.startswith("/") or "\x00" in path:
            raise ValueError("Claude engine path is invalid")
        normalized = os.path.normpath(path)
        try:
            contained = os.path.commonpath((self.root, normalized)) == self.root
        except ValueError:
            contained = False
        if (
            not contained
            or normalized != path
            or (normalized == self.root and not allow_root)
        ):
            raise ValueError("Claude engine path escaped its managed state root")
        return normalized

    async def _run_managed_script(
        self, script: str, args: list[str], *, payload: bytes = b""
    ) -> None:
        """Run bounded, secret-free Python code and send content over stdin."""
        command = ["python3", "-c", script, *args]
        if len(command) > 8 or any(len(arg) > 4096 for arg in command):
            raise ValueError("Claude managed operation exceeds the command limit")
        stream = await self.accessor.open_process(
            ProcessStreamLaunch(command, workdir=HARNESS_WORKSPACE_ROOT, timeout=30)
        )
        try:
            for offset in range(0, len(payload), 64 * 1024):
                await stream.send(payload[offset : offset + 64 * 1024])
            await stream.send_eof()
            # The scripts are silent; drain anyway so a future small diagnostic
            # cannot block child exit. Never include remote output in exceptions.
            while await stream.receive():
                pass
            exit_code = await stream.wait_closed()
            if exit_code != 0:
                raise RuntimeError("Claude managed workspace operation failed")
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()

    async def ensure_managed_dir(self, path: str) -> None:
        """Create a managed directory while refusing symlinked path components."""
        path = self._validate_managed_path(path)
        await self._run_managed_script(_SAFE_MKDIR_SCRIPT, [self.root, path])

    async def write_managed_file(self, path: str, payload: bytes) -> None:
        """Atomically write a private managed file without following symlinks."""
        path = self._validate_managed_path(path)
        raw = bytes(payload)
        if len(raw) > MAX_MANAGED_FILE_BYTES:
            raise ValueError("Claude managed file exceeds the size limit")
        await self._run_managed_script(
            _SAFE_WRITE_SCRIPT,
            [self.root, path, "600", str(MAX_MANAGED_FILE_BYTES)],
            payload=raw,
        )

    async def _remove_managed_tree(self, path: str) -> None:
        """Remove one generated directory tree without crossing symlinks."""
        path = self._validate_managed_path(path)
        await self._run_managed_script(_SAFE_REMOVE_TREE_SCRIPT, [self.root, path])

    async def write_skills_plugin(
        self,
        path: str,
        skills: Sequence[SkillDocumentLike],
        *,
        load: BlobLoader = load_skill_blobs,
    ) -> dict[str, str]:
        """Write selected skill folders as a private, session-scoped Claude plugin.

        The skills supplied by the harness are trusted, pre-authorized skill
        snapshots. They are never interpreted as paths, names, permissions, or
        shell commands. A generated manifest declares only the plugin metadata;
        each SKILL.md remains the exact authored skill content, and folders
        whose content did not change since the last turn are not written
        again.
        """
        packages = validate_claude_skills(skills)
        plugin_dir = self._validate_managed_path(f"{path}/opencuria-skills")
        root = f"{plugin_dir}/.claude-plugin"
        skills_root = f"{plugin_dir}/skills"
        folders = _skill_folders(packages)
        if not folders:
            # This is an exclusively generated directory below this harness
            # session's managed root; clear it when no skill is selected.
            await self._remove_managed_tree(plugin_dir)
            return {}
        await self.ensure_managed_dir(root)
        await self.ensure_managed_dir(skills_root)
        manifest = {
            "name": "opencuria-managed-skills",
            "version": "1.0.0",
            "description": "Session-scoped skills selected in OpenCuria",
        }
        await self.write_managed_file(
            f"{root}/plugin.json", json.dumps(manifest, separators=(",", ":")).encode()
        )
        try:
            await sync_skill_folders(
                self.accessor,
                SkillRoot(skills_root, prune="all", base=self.root),
                folders,
                load=load,
            )
        except SkillTreeError:
            raise RuntimeError("Claude managed workspace operation failed") from None
        return {
            f"opencuria-managed-skills:{folder.name}": folder.name for folder in folders
        }

    def cli_environment(self, config_dir: str) -> dict[str, str]:
        """Build the allowlisted CLI environment for the isolated SDK session."""
        clean_auth = validate_harness_env(self.auth_env)
        if set(clean_auth) - AUTH_ENV_KEYS:
            raise ValueError("Claude auth_env contains an unsupported credential name")
        if len(clean_auth) != 1:
            raise ValueError("Claude auth_env must provide exactly one credential")
        return {
            **clean_auth,
            "CLAUDE_CONFIG_DIR": config_dir,
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            "CLAUDE_AGENT_SDK_VERSION": self.sdk_version,
            "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
            # The engine sees the CLI's idle/running states too: they tell it
            # when no background task can wake the agent any more.
            "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
            "DISABLE_UPDATES": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            # Forks inherit the parent's tools instead of an OpenCuria child scope.
            "CLAUDE_CODE_FORK_SUBAGENT": "0",
            # TodoWrite instead of the Task tools: every call carries the whole
            # list, and the list is restored from the transcript on resume.
            "CLAUDE_CODE_ENABLE_TASKS": "0",
        }

    @staticmethod
    def mcp_cli_config(servers: Iterable[str]) -> dict[str, Any]:
        """Describe the in-process servers, the only ones of this engine."""
        return {"mcpServers": {name: {"type": "sdk", "name": name} for name in servers}}

    @staticmethod
    def valid_external_session_id(value: str) -> str:
        """Require Claude external transcript identifiers to be UUIDs."""
        try:
            return str(uuid.UUID((value or "").strip()))
        except (ValueError, AttributeError):
            raise ValueError("Claude external session id must be a UUID") from None

    @staticmethod
    def sdk_system_prompt() -> SystemPromptPreset:
        """Retain Claude Code's native preset while SDK applies its options."""
        return {"type": "preset", "preset": "claude_code", "snapshot": False}

    @staticmethod
    def settings(mode: str) -> dict[str, Any]:
        """Configure native features without bypassing permission hooks."""
        del mode
        return {
            "permissions": {"deny": ["ExitPlanMode", "AskUserQuestion"]},
            "autoMemoryEnabled": False,
            "env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        }

    def build_command(self, launch: CliLaunch) -> list[str]:
        """Build bounded CLI arguments while preserving the SDK's session mode."""
        external_session_id = launch.external_session_id
        session_id = (
            self.valid_external_session_id(external_session_id)
            if external_session_id
            else ""
        )
        argv = [
            launch.binary,
            "--output-format",
            "stream-json",
            "--verbose",
            "--input-format",
            "stream-json",
            "--setting-sources=",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps(self.mcp_cli_config(launch.mcp_servers), separators=(",", ":")),
            "--include-partial-messages",
            "--include-hook-events",
            "--permission-prompts",
            "host",
            "--permission-prompt-tool",
            "stdio",
            "--no-chrome",
            "--permission-mode",
            launch.permission_mode,
            "--append-system-prompt-file",
            launch.prompt_path,
            "--model",
            launch.model,
        ]
        argv.extend(["--tools", ",".join(launch.native_tools)])
        if launch.effort:
            argv.extend(["--effort", launch.effort])
        if external_session_id:
            # A call to continue with needs the hooks of the initialize request.
            argv.extend([f"--resume={session_id}", "--await-initialize"])
        else:
            fresh_id = self.valid_external_session_id(launch.fresh_session_id)
            argv.append(f"--session-id={fresh_id}")
        if launch.has_session_store:
            argv.append("--session-mirror")
        if launch.plugin_dir:
            argv.extend(["--plugin-dir", launch.plugin_dir])
        if launch.settings_path:
            argv.extend(["--settings", launch.settings_path])
        argv.extend(["--disallowedTools", "AskUserQuestion,ExitPlanMode"])
        if len(argv) > 64 or any(len(item) > 4096 for item in argv):
            raise ValueError("Claude CLI argv exceeds the bounded command limit")
        return argv


__all__ = [
    "AUTH_ENV_KEYS",
    "CLI_TOTAL_COST_KEY",
    "MANAGED_STATE_PREFIX",
    "MAX_SKILL_BODY_BYTES",
    "MAX_SKILL_COUNT",
    "ClaudeRuntimeState",
    "CliLaunch",
    "validate_claude_skills",
]
