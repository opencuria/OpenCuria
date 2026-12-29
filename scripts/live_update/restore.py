"""Prove the installer's pre-update dump restores into an empty database."""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from live_update.tools import CheckError, ask, expect
from release.versions import Version
from repo_rules.repository import run_program

_CONTAINER = ("docker", "exec", "-i", "opencuria_db")
_ROLE = ("-U", "opencuria")


@dataclass(frozen=True)
class FirstRuns:
    """The workspace and completed conversations created before the update."""

    workspace: str
    sessions: tuple[str, ...]


def check_backup(
    installation: Path,
    old: Version,
    new: Version,
    runs: FirstRuns,
    *,
    prefix: tuple[str, ...] = _CONTAINER,
) -> None:
    """Restore only the dump of this update, never over the running installation."""
    dumps = sorted((installation / "backups").glob(f"*-{old}-{new}.dump"))
    expect(dumps, f"a completed database backup for {old} to {new}")
    database = f"restore_check_{uuid4().hex}"
    ask([*prefix, "createdb", *_ROLE, database])
    try:
        restore = [*prefix, "pg_restore", *_ROLE, "-d", database, "--exit-on-error"]
        result = run_program(restore, stdin=dumps[-1].read_bytes(), seconds=300)
        if result.returncode:
            raise CheckError(f"Could not restore {dumps[-1].name}")
        # Match the exact conversations of the first runs. Both sides of each
        # conversation must survive under the same workspace and organization.
        sql = """
            SELECT w.id, s.id
            FROM organizations_organization o
            JOIN runners_workspace w ON w.organization_id = o.id
            JOIN harness_session s ON s.workspace_id = w.id AND s.organization_id = o.id
            JOIN harness_message m ON m.session_id = s.id
            WHERE EXISTS(SELECT FROM accounts_user WHERE is_superuser)
              AND EXISTS(SELECT FROM django_migrations)
            GROUP BY w.id, s.id
            HAVING bool_or(m.role = 'user') AND bool_or(m.role = 'assistant')
        """
        check = [*prefix, "psql", *_ROLE, "-d", database, "-AtXc", sql]
        restored = set(ask(check).splitlines())
        expected = {f"{runs.workspace}|{session}" for session in runs.sessions}
        expect(
            expected and len(expected) == len(runs.sessions) and expected <= restored,
            "the restored admin, migrations and first chat of every engine",
        )
    finally:
        ask([*prefix, "dropdb", *_ROLE, database])
