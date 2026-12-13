"""Path locks of the file tools."""

from __future__ import annotations


def test_file_locks_fold_case_only_for_case_insensitive_guests() -> None:
    """Windows paths differing in case share one read-modify-write lock."""
    from apps.harness.tools.file_locks import get_lock

    assert get_lock("/workspace/A.txt") is not get_lock("/workspace/a.txt")
    assert get_lock("/workspace/B.txt", case_sensitive=False) is get_lock(
        "/workspace/b.txt", case_sensitive=False
    )
