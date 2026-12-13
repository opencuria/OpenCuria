"""Manage persistent workspace credentials and their guest path constants.

Workspace helpers and the file manager provide shell-path and archive helpers
without importing ``src.service``.
"""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Awaitable
from typing import TypeVar

import structlog
from structlog.typing import FilteringBoundLogger

from src.models import CredentialFile, WorkspaceCredentials
from src.runtime.base import COMMAND_OUTPUT_LIMIT, RuntimeBackend

from .files import build_tar_entries as _build_tar_entries_impl
from .workspace_helpers import credential_path_helpers as _credential_path_helpers

logger = structlog.get_logger(__name__)

_T = TypeVar("_T")

WORKSPACE_CREDENTIAL_DIR = "/root/.opencuria-credentials"
WORKSPACE_CREDENTIAL_MANIFEST = "/root/.opencuria-credentials/manifest"
WORKSPACE_CREDENTIAL_ENV_FILE = "/root/.opencuria-env.sh"
WORKSPACE_CREDENTIAL_PROFILE_D = "/etc/profile.d/opencuria-env.sh"
WORKSPACE_CREDENTIAL_BASHRC = "/root/.bashrc"
WORKSPACE_CREDENTIAL_BASHRC_LINE = (
    f"test -f {WORKSPACE_CREDENTIAL_ENV_FILE} && . {WORKSPACE_CREDENTIAL_ENV_FILE}"
)
WORKSPACE_CREDENTIAL_ENVIRONMENT = "/etc/environment"
WORKSPACE_CREDENTIAL_ENVIRONMENT_START = "# OPENCURIA_CREDENTIALS_START"
WORKSPACE_CREDENTIAL_ENVIRONMENT_END = "# OPENCURIA_CREDENTIALS_END"


class _CredentialInstall:
    """The staging archive and install script of one credential set."""

    def __init__(self) -> None:
        self.staging_dir = WORKSPACE_CREDENTIAL_DIR
        self.archive_files: list[tuple[str, bytes, int]] = []
        self.installed_paths: list[str] = [
            WORKSPACE_CREDENTIAL_ENV_FILE,
            WORKSPACE_CREDENTIAL_PROFILE_D,
            WORKSPACE_CREDENTIAL_MANIFEST,
        ]
        self.install_lines = [
            "#!/bin/sh",
            "set -eu",
            *_credential_path_helpers(),
            (
                f"mkdir -p {shlex.quote(WORKSPACE_CREDENTIAL_DIR)} "
                "/root/.ssh /etc/profile.d"
            ),
            (
                f"install -m 600 {shlex.quote(self.staging_dir + '/env.sh')} "
                f"{shlex.quote(WORKSPACE_CREDENTIAL_ENV_FILE)}"
            ),
            (
                f"install -m 644 {shlex.quote(self.staging_dir + '/profile.d.sh')} "
                f"{shlex.quote(WORKSPACE_CREDENTIAL_PROFILE_D)}"
            ),
            "opencuria_strip_environment_block",
            (
                f"printf '%s\\n' {shlex.quote(WORKSPACE_CREDENTIAL_ENVIRONMENT_START)} "
                f">> {shlex.quote(WORKSPACE_CREDENTIAL_ENVIRONMENT)}"
            ),
        ]

    def add_environment(self, env_vars: dict[str, str]) -> None:
        """Export the variables in a sourced file and ``/etc/environment``."""
        env_export_lines = [
            "#!/bin/sh",
            'export PATH="/root/.local/bin:$PATH"',
        ]
        for key, value in env_vars.items():
            env_export_lines.append(f"export {key}={shlex.quote(str(value))}")
            self.install_lines.append(
                "printf '%s\\n' "
                f"{shlex.quote(f'{key}={value}')} "
                f">> {shlex.quote(WORKSPACE_CREDENTIAL_ENVIRONMENT)}"
            )
        self.install_lines.append(
            f"printf '%s\\n' {shlex.quote(WORKSPACE_CREDENTIAL_ENVIRONMENT_END)} "
            f">> {shlex.quote(WORKSPACE_CREDENTIAL_ENVIRONMENT)}"
        )
        self.archive_files.append(
            ("env.sh", ("\n".join(env_export_lines) + "\n").encode("utf-8"), 0o600)
        )
        self.archive_files.append(
            ("profile.d.sh", (f"{WORKSPACE_CREDENTIAL_BASHRC_LINE}\n").encode(), 0o644)
        )
        self.install_lines.extend(
            [
                f"touch {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)}",
                (
                    f"if ! grep -qxF {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC_LINE)} "
                    f"{shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)}; then"
                ),
                (
                    f"  printf '%s\\n' {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC_LINE)} "
                    f">> {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)}"
                ),
                "fi",
            ]
        )

    def add_files(self, credential_files: list[CredentialFile]) -> None:
        """Stage each file and install it at its resolved target path."""
        files_dir = f"{self.staging_dir}/files"
        for index, credential_file in enumerate(credential_files, start=1):
            source_abspath = f"{files_dir}/credential_{index}"
            target_path = str(credential_file["target_path"])
            mode = int(credential_file.get("mode", 0o600))
            content = str(credential_file.get("content", ""))
            self.archive_files.append(
                (f"files/credential_{index}", content.encode("utf-8"), 0o600)
            )
            self.install_lines.extend(
                [
                    (
                        "target_path=$(opencuria_resolve_credential_path "
                        f"{shlex.quote(target_path)})"
                    ),
                    'mkdir -p "$(dirname "$target_path")"',
                    f'install -m {mode:o} {shlex.quote(source_abspath)} "$target_path"',
                ]
            )
            self.installed_paths.append(target_path)

    def add_ssh_keys(self, ssh_keys: list[str]) -> None:
        """Install the keys with an SSH config that offers only them."""
        ssh_dir = f"{self.staging_dir}/ssh"
        config_lines = [
            "Host *",
            "    StrictHostKeyChecking accept-new",
            "    UserKnownHostsFile /root/.ssh/known_hosts",
            "    IdentitiesOnly yes",
        ]
        for index, key_pem in enumerate(ssh_keys):
            key_name = "id_ed25519" if index == 0 else f"id_ed25519_{index + 1}"
            self.archive_files.append(
                (f"ssh/{key_name}", key_pem.rstrip().encode("utf-8") + b"\n", 0o600)
            )
            self.install_lines.append(
                f"install -m 600 {shlex.quote(ssh_dir + '/' + key_name)} "
                f"{shlex.quote('/root/.ssh/' + key_name)}"
            )
            config_lines.append(f"    IdentityFile /root/.ssh/{key_name}")
            self.installed_paths.append(f"/root/.ssh/{key_name}")
        self.archive_files.append(("ssh/known_hosts", b"", 0o600))
        self.archive_files.append(
            ("ssh/config", ("\n".join(config_lines) + "\n").encode("utf-8"), 0o600)
        )
        self.install_lines.extend(
            [
                (
                    f"install -m 600 {shlex.quote(ssh_dir + '/config')} "
                    "/root/.ssh/config"
                ),
                (
                    f"install -m 600 {shlex.quote(ssh_dir + '/known_hosts')} "
                    "/root/.ssh/known_hosts"
                ),
            ]
        )
        self.installed_paths.extend(["/root/.ssh/config", "/root/.ssh/known_hosts"])

    def archive(self) -> bytes:
        """Return the staging archive with the manifest and install script."""
        manifest = "".join(f"{path}\n" for path in self.installed_paths)
        files = [
            *self.archive_files,
            ("manifest", manifest.encode("utf-8"), 0o600),
            (
                "install.sh",
                ("\n".join(self.install_lines) + "\n").encode("utf-8"),
                0o700,
            ),
        ]
        return _build_tar_entries_impl(files)


class CredentialManager:
    """Own persistent workspace credential inject / remove operations."""

    def __init__(self, *, sync_timeout: float = 120) -> None:
        self._sync_timeout = sync_timeout

    async def _within_deadline(self, operation: Awaitable[_T]) -> _T:
        try:
            return await asyncio.wait_for(operation, timeout=self._sync_timeout)
        except asyncio.TimeoutError as exc:
            # Abandoning SSH is not scrub proof. Lifecycle handlers record the
            # outcome as unknown; recovery quiesces the exact guest before
            # releasing its durable reservation.
            raise RuntimeError(
                "Workspace credential synchronization exceeded "
                f"its {self._sync_timeout:g}s execution limit"
            ) from exc

    async def remove_workspace_credentials(
        self, runtime: RuntimeBackend, instance_id: str, log: FilteringBoundLogger
    ) -> None:
        """Remove credential material within a bounded execution period."""
        await self._within_deadline(
            self._remove_workspace_credentials(runtime, instance_id, log)
        )

    async def _remove_workspace_credentials(
        self, runtime: RuntimeBackend, instance_id: str, log: FilteringBoundLogger
    ) -> None:
        """Idempotently remove persisted credential material from a workspace."""
        cleanup_script = "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                *_credential_path_helpers(),
                f"manifest={shlex.quote(WORKSPACE_CREDENTIAL_MANIFEST)}",
                'if [ -f "$manifest" ]; then',
                '  while IFS= read -r file_path || [ -n "$file_path" ]; do',
                '    [ -z "$file_path" ] && continue',
                '    rm -f "$(opencuria_resolve_credential_path "$file_path")"',
                '  done < "$manifest"',
                "fi",
                "opencuria_strip_environment_block",
                (
                    f"rm -f {shlex.quote(WORKSPACE_CREDENTIAL_ENV_FILE)} "
                    f"{shlex.quote(WORKSPACE_CREDENTIAL_PROFILE_D)}"
                ),
                f"if [ -f {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)} ]; then",
                "  tmp_bashrc=$(mktemp)",
                (
                    f"  grep -vxF {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC_LINE)} "
                    f'{shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)} > "$tmp_bashrc" || true'
                ),
                f'  cat "$tmp_bashrc" > {shlex.quote(WORKSPACE_CREDENTIAL_BASHRC)}',
                '  rm -f "$tmp_bashrc"',
                "fi",
                "rm -f /root/.ssh/id_ed25519 /root/.ssh/id_ed25519_*",
                "rm -f /root/.ssh/config /root/.ssh/known_hosts",
                f"rm -rf {shlex.quote(WORKSPACE_CREDENTIAL_DIR)}",
                "rm -rf /tmp/opencuria-op-*",
                (
                    "find /var/lib/cloud/instances -type f "
                    "\\( -name 'user-data.txt' -o -name 'user-data.txt.i' "
                    "-o -name 'cloud-config.txt' -o -path '*/scripts/runcmd' \\) "
                    "-delete 2>/dev/null || true"
                ),
            ]
        )
        exit_code, output = await runtime.exec_command_wait(
            instance_id,
            command=["sh", "-lc", cleanup_script],
            workdir="/root",
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(f"Failed to remove workspace credentials: {output}")
        log.info("workspace_credentials_removed")

    async def inject_workspace_credentials(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        credentials: WorkspaceCredentials,
        log: FilteringBoundLogger,
    ) -> bool:
        """Replace credentials within a bounded execution period."""
        return await self._within_deadline(
            self._inject_workspace_credentials(runtime, instance_id, credentials, log)
        )

    async def _inject_workspace_credentials(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        credentials: WorkspaceCredentials,
        log: FilteringBoundLogger,
    ) -> bool:
        """Persist credentials on the workspace disk, replacing any previous set.

        Returns True when credential material was written, False when the
        workspace has no attached secrets after a clean remove.
        """
        await self.remove_workspace_credentials(runtime, instance_id, log)
        if credentials.empty:
            return False
        install = _CredentialInstall()
        install.add_environment(credentials.env_vars)
        install.add_files(credentials.files)
        if credentials.ssh_keys:
            install.add_ssh_keys(credentials.ssh_keys)
        staging_dir = install.staging_dir
        exit_code, output = await runtime.exec_command_wait(
            instance_id,
            command=[
                "mkdir",
                "-p",
                staging_dir,
                f"{staging_dir}/files",
                f"{staging_dir}/ssh",
            ],
            workdir="/root",
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(
                f"Failed to create credential staging directory: {output}"
            )
        await runtime.put_archive(instance_id, staging_dir, install.archive())
        install_path = f"{staging_dir}/install.sh"
        exit_code, output = await runtime.exec_command_wait(
            instance_id,
            command=["sh", "-lc", f". {shlex.quote(install_path)}"],
            workdir="/root",
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(f"Failed to inject workspace credentials: {output}")
        log.info(
            "workspace_credentials_injected",
            has_env=bool(credentials.env_vars),
            file_count=len(credentials.files),
            ssh_key_count=len(credentials.ssh_keys),
        )
        return True


__all__ = [
    "WORKSPACE_CREDENTIAL_BASHRC",
    "WORKSPACE_CREDENTIAL_BASHRC_LINE",
    "WORKSPACE_CREDENTIAL_DIR",
    "WORKSPACE_CREDENTIAL_ENVIRONMENT",
    "WORKSPACE_CREDENTIAL_ENVIRONMENT_END",
    "WORKSPACE_CREDENTIAL_ENVIRONMENT_START",
    "WORKSPACE_CREDENTIAL_ENV_FILE",
    "WORKSPACE_CREDENTIAL_MANIFEST",
    "WORKSPACE_CREDENTIAL_PROFILE_D",
    "CredentialManager",
]
