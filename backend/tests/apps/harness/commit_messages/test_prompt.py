"""Tests for commit subject prompt material and model output cleanup."""

from __future__ import annotations

import pytest

from apps.harness.commit_messages.prompt import (
    MAX_DIFF_CHARS,
    MAX_FILE_DIFF_CHARS,
    MAX_FILES,
    build_commit_message_prompt,
    changes_to_describe,
    normalize_commit_subject,
)
from tests.apps.harness.commit_messages.diff_fixtures import (
    STAGED,
    UNSTAGED,
    diff_file,
)


def test_prompt_prefers_staged_changes_and_lists_style_subjects() -> None:
    """Staged files are described with their patch; style subjects come first."""
    prompt = build_commit_message_prompt(
        {"staged": [STAGED], "unstaged": [UNSTAGED]},
        ["feat(api): add login", "  ", "fix: typo"],
    )

    assert prompt.startswith(
        "Recent commit subjects:\n- feat(api): add login\n- fix: typo"
    )
    assert "Staged changes (1 files):\nM src/auth.py (+1 -1)" in prompt
    assert "-  return 1\n+  return 2" in prompt
    assert "README.md" not in prompt


def test_prompt_falls_back_to_unstaged_and_is_empty_without_changes() -> None:
    """Without staged files all working-tree changes are described."""
    prompt = build_commit_message_prompt({"staged": [], "unstaged": [UNSTAGED]})
    assert prompt.startswith("Changes (1 files):\nM README.md (+1 -0)")
    assert build_commit_message_prompt({"staged": [], "unstaged": []}) == ""
    assert build_commit_message_prompt(None) == ""


def test_prompt_bounds_large_diffs_but_keeps_every_file_header() -> None:
    """Huge patches are clipped while all file names stay visible."""
    big = [diff_file(f"f{i}.txt", *[("add", "x" * 200)] * 200) for i in range(20)]
    prompt = build_commit_message_prompt({"staged": big})

    assert all(f"M f{i}.txt (+200 -0)" in prompt for i in range(20))
    assert "[remaining diffs omitted]" in prompt
    assert "[diff truncated]" in prompt
    assert len(prompt) < MAX_DIFF_CHARS + 5_000


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("fix(auth): return the right code\n", "fix(auth): return the right code"),
        ('"Add login retry"', "Add login retry"),
        ("```\nfeat: add retry\n```", "feat: add retry"),
        ("Commit message: **Add retry**", "Add retry"),
        ("`fix: handle null ids`", "fix: handle null ids"),
        ("fix: handle `null` ids", "fix: handle `null` ids"),
        ('fix: rename "foo"', 'fix: rename "foo"'),
        ("\n\n", ""),
    ],
)
def test_normalize_commit_subject(raw: str, expected: str) -> None:
    """Model output is reduced to one plain subject line."""
    assert normalize_commit_subject(raw) == expected


def test_normalize_commit_subject_clamps_at_a_word_boundary() -> None:
    """Overlong subjects are cut at a word boundary."""
    result = normalize_commit_subject("word " * 40)
    assert len(result) <= 100
    assert result.endswith("word")


def test_changes_to_describe_prefers_staged_and_ignores_malformed_entries() -> None:
    assert changes_to_describe({"staged": [STAGED, "junk"]}) == (
        "Staged changes",
        [STAGED],
    )
    assert changes_to_describe({"staged": ["junk"], "unstaged": [UNSTAGED]}) == (
        "Changes",
        [UNSTAGED],
    )
    assert changes_to_describe(None) == ("Changes", [])
    assert changes_to_describe({"unstaged": "nope"}) == ("Changes", [])


def test_file_headers_show_renames_binaries_and_default_status() -> None:
    renamed = {**STAGED, "old_path": "a.py", "new_path": "b.py", "status": "R"}
    deleted = {"old_path": "gone.py", "new_path": "", "status": "D", "patch": ""}
    binary = {"new_path": "logo.png", "binary": True, "additions": 3}
    prompt = build_commit_message_prompt({"staged": [renamed, deleted, binary]})
    assert "R a.py -> b.py (+1 -1)" in prompt
    assert "D gone.py (+0 -0)" in prompt
    assert "M logo.png (binary)" in prompt
    assert "--- a.py -> b.py\n@@" in prompt
    assert "--- gone.py" not in prompt


def test_prompt_lists_at_most_the_file_limit_and_counts_the_rest() -> None:
    files = [diff_file(f"f{i}.txt") for i in range(MAX_FILES + 3)]
    prompt = build_commit_message_prompt({"staged": files})
    assert f"Staged changes ({MAX_FILES + 3} files):" in prompt
    assert f"M f{MAX_FILES - 1}.txt" in prompt
    assert f"M f{MAX_FILES}.txt" not in prompt
    assert "... and 3 more files" in prompt
    assert "Diff:" not in prompt


def test_each_patch_gets_at_most_its_share_of_the_budget() -> None:
    long_patch = {**STAGED, "patch": "x" * (MAX_FILE_DIFF_CHARS + 10)}
    prompt = build_commit_message_prompt({"staged": [long_patch, UNSTAGED]})
    assert "x" * MAX_FILE_DIFF_CHARS + "\n[diff truncated]" in prompt
    assert "x" * (MAX_FILE_DIFF_CHARS + 1) not in prompt
    assert "--- README.md\n@@ -1,2 +1,2 @@\n+Docs" in prompt


def test_style_subjects_are_trimmed_and_limited_to_ten() -> None:
    subjects = [f" s{i} " for i in range(12)]
    prompt = build_commit_message_prompt({"staged": [STAGED]}, subjects)
    assert "- s0\n" in prompt
    assert "- s9\n" in prompt
    assert "s10" not in prompt
    assert "Recent commit subjects" not in build_commit_message_prompt(
        {"staged": [STAGED]}, ["  "]
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Subject: add retry", "add retry"),
        ("COMMIT SUBJECT : add retry", "add retry"),
        ("„Fehler beheben“", "Fehler beheben"),
        ("„a„ b“", "„a„ b“"),
        ("“Fix it”", "Fix it"),
        ("'fix: it'", "fix: it"),
        ('"a" and "b"', '"a" and "b"'),
        ('"', '"'),
        ("  fix:   many    spaces  ", "fix: many spaces"),
        ("```text\n```\nsecond line wins", "second line wins"),
        (None, ""),
    ],
)
def test_normalize_commit_subject_drops_labels_wrappers_and_fences(
    raw: str | None, expected: str
) -> None:
    assert normalize_commit_subject(raw or "") == expected


def test_normalize_commit_subject_trims_trailing_separators_after_the_cut() -> None:
    result = normalize_commit_subject("a" * 95 + ", - bbbbbbbbbbbb")
    assert result == "a" * 95
