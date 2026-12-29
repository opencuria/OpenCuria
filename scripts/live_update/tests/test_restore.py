"""The backup check only removes the temporary database it created."""

import pytest

from live_update.restore import FirstRuns, check_backup
from live_update.tools import CheckError
from release.versions import required

CHATS = FirstRuns("workspace", ("first", "second"))


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ("echo 'workspace|first'; echo 'workspace|second'", ""),
        ("echo 'workspace|first'; echo 'other|second'", "restored admin"),
        ("echo f", "restored admin"),
        ("exit 1", "failed"),
    ],
)
def test_restore_in_isolation(tmp_path, programs, answer, error):
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "today-1.1-1.2.dump").write_bytes(b"snapshot")
    programs.add("createdb", "exit 0")
    programs.add("dropdb", "exit 0")
    programs.add("pg_restore", 'test "$(cat)" = snapshot')
    programs.add("psql", answer)
    args = (tmp_path, required("1.1"), required("1.2"), CHATS)
    if error:
        with pytest.raises(CheckError, match=error):
            check_backup(*args, prefix=())
    else:
        check_backup(*args, prefix=())
    db = programs.calls[0].split()[-1]
    assert db.startswith("restore_check_")
    assert programs.calls[1] == f"pg_restore -U opencuria -d {db} --exit-on-error"
    assert programs.calls[-1] == f"dropdb -U opencuria {db}"


def test_a_failed_restore_removes_only_the_disposable_database(tmp_path, programs):
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "today-1.1-1.2.dump").write_bytes(b"broken")
    programs.add("createdb", "exit 0")
    programs.add("pg_restore", "exit 1")
    programs.add("dropdb", "exit 0")
    with pytest.raises(CheckError, match="Could not restore"):
        check_backup(tmp_path, required("1.1"), required("1.2"), CHATS, prefix=())
    database = programs.calls[0].split()[-1]
    assert database.startswith("restore_check_")
    assert programs.calls[-1] == f"dropdb -U opencuria {database}"


def test_a_partial_or_old_dump_is_not_a_backup(tmp_path, programs):
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "today-1.1-1.2.dump.partial").touch()
    (backups / "older-1.0-1.1.dump").touch()
    with pytest.raises(CheckError, match="completed database backup"):
        check_backup(tmp_path, required("1.1"), required("1.2"), CHATS)
    assert not programs.calls
