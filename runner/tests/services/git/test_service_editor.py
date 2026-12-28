"""Editor saves and partial (hunk) staging against real Git and files."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
import uuid
from pathlib import Path

import pytest

from src.models import WorkspaceInfo
from src.services.files import FileManager
from src.services.git.protocol import GitResult
from src.services.git.service import GitService
from src.services.workspace_targets import WorkspaceTargets
from tests.support.git import FakeGitRuntime, commit_file, git, make_repo
from tests.support.local_runtime import run_guest_command


class EditorRuntime(FakeGitRuntime):
    """Run the production editor scripts against the translated workspace."""

    async def exec_command_wait(
        self, instance_id, command, workdir=None, env=None, *, max_output: int
    ):
        if command[:2] == ["python3", "-c"]:
            script = command[2].replace(
                'root="/workspace"', f"root={self.workspace_root!r}"
            )
            payload = json.loads("".join(command[3:]))
            for key in ("path", "temporary"):
                if payload.get(key, "").startswith("/workspace/"):
                    payload[key] = self.host_path(payload[key])
            argv = ["python3", "-c", script, json.dumps(payload)]
            result = await run_guest_command(
                argv, cwd=self.host_path(workdir), timeout=15
            )
            return result.returncode, result.stdout + result.stderr
        if command[:3] == ["rm", "-f", "--"]:
            await asyncio.to_thread(Path(self.host_path(command[-1])).unlink, True)
            return 0, ""
        return await super().exec_command_wait(
            instance_id, command, workdir, env, max_output=max_output
        )

    async def _extract_archive(self, instance_id, path, data):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            archive.extractall(self.host_path(path), filter="data")


class Editor:
    """Git editor operations and editor file saves on one workspace."""

    def __init__(self, root: Path) -> None:
        runtime = EditorRuntime(root)
        self.root = Path(runtime.workspace_root)
        self.repo = self.root / "repo"
        self.workspace_id = uuid.uuid4()
        info = WorkspaceInfo(self.workspace_id, "editor-instance", "running")
        self.git = GitService(lambda _: info, lambda _: runtime)
        self.files = FileManager(WorkspaceTargets(lambda _: info, lambda _: runtime))

    async def op(self, operation: str, **args: object) -> GitResult:
        return await self.git.execute_git_operation(
            self.workspace_id, operation, "/workspace/repo", args
        )

    async def content(self, path: str, revision: str = "index") -> GitResult:
        result = await self.op("file_content", path=path, revision=revision)
        assert result["ok"], result
        return result

    async def patch_args(
        self, path: str, patch: str, old_path: str | None = None
    ) -> dict[str, object]:
        args: dict[str, object] = {
            "path": path,
            "patch": patch,
            "expected_index_revision": (await self.content(path))["revision"],
            "expected_worktree_revision": (await self.content(path, "worktree"))[
                "revision"
            ],
        }
        if old_path is not None:
            args["old_path"] = old_path
            args["expected_head_revision"] = (await self.content(old_path, "head"))[
                "revision"
            ]
        return args

    async def patch(self, operation: str, path: str, patch: str, *, old_path=None):
        args = await self.patch_args(path, patch, old_path)
        return args, await self.op(operation, **args)

    def index(self, path: str) -> str:
        return git(self.repo, "show", ":" + path)


@pytest.fixture
def editor(tmp_path: Path, git_env: None) -> Editor:
    make_repo(tmp_path / "repo")
    return Editor(tmp_path)


async def test_partial_stage_unstage_and_revert_keep_other_hunks(
    editor: Editor,
) -> None:
    original = "one\ntwo\nthree\nfour\nfive\nsix\n"
    commit_file(editor.repo, "source.txt", original, "Source")
    (editor.repo / "source.txt").write_text("one\nTWO\nthree\nfour\nFIVE\nsix\n")
    first = "@@ -2,1 +2,1 @@\n-two\n+TWO\n"

    args, staged = await editor.patch("stage_patch", "source.txt", first)
    assert staged["ok"], staged
    assert editor.index("source.txt") == original.replace("two", "TWO")
    assert (editor.repo / "source.txt").read_text().endswith("FIVE\nsix\n")
    # A stale click never applies the same patch to a different state.
    assert (await editor.op("discard_patch", **args))["code"] == "stale_document"

    _, unstaged = await editor.patch(
        "unstage_patch", "source.txt", first, old_path="source.txt"
    )
    assert unstaged["ok"]
    assert editor.index("source.txt") == original
    _, reverted = await editor.patch(
        "discard_patch", "source.txt", "@@ -5,1 +5,1 @@\n-five\n+FIVE\n"
    )
    assert reverted["ok"]
    assert (editor.repo / "source.txt").read_text() == original.replace("two", "TWO")


async def test_new_files_and_missing_sides(editor: Editor) -> None:
    path = 'é $(touch INJECTED) " name.txt'
    (editor.repo / path).write_text("first\nsecond\n")
    root = git(editor.repo, "rev-parse", "HEAD").strip()
    parent = await editor.content("README.md", root + "^")
    assert (parent["content"], parent["revision"]) == ("", "missing")
    assert (await editor.content(path))["revision"] == "missing"

    _, staged = await editor.patch("stage_patch", path, "@@ -0,0 +2,1 @@\n+second\n")
    assert staged["ok"]
    assert editor.index(path) == "second\n"
    assert not (editor.repo / "INJECTED").exists()
    _, unstaged = await editor.patch(
        "unstage_patch", path, "@@ -0,0 +1,1 @@\n+second\n", old_path=path
    )
    assert unstaged["ok"]
    assert git(editor.repo, "ls-files", "--", path) == ""
    assert (editor.repo / path).read_text() == "first\nsecond\n"

    (editor.repo / path).unlink()
    assert (await editor.content(path, "worktree"))["revision"] == "missing"
    git(editor.repo, "checkout", "-q", "--orphan", "empty")
    assert (await editor.content("README.md", "head"))["revision"] == "missing"


async def test_deleted_file_stage_and_restore(editor: Editor) -> None:
    (editor.repo / "README.md").unlink()
    deletion = "@@ -1,1 +0,0 @@\n-# test\n"
    assert (await editor.patch("stage_patch", "README.md", deletion))[1]["ok"]
    assert git(editor.repo, "ls-files", "--", "README.md") == ""
    git(editor.repo, "reset", "-q", "HEAD", "--", "README.md")
    assert (await editor.patch("discard_patch", "README.md", deletion))[1]["ok"]
    assert (editor.repo / "README.md").read_text() == "# test\n"


async def test_unstage_keeps_renames_and_rejects_a_changed_head(editor: Editor) -> None:
    commit_file(editor.repo, "old.txt", "a\nb\n", "Old path")
    git(editor.repo, "mv", "old.txt", "new.txt")
    (editor.repo / "new.txt").write_text("a\nB\n")
    git(editor.repo, "add", "new.txt")

    _, result = await editor.patch(
        "unstage_patch", "new.txt", "@@ -2 +2 @@\n-b\n+B\n", old_path="old.txt"
    )

    assert result["ok"], result
    assert editor.index("new.txt") == "a\nb\n"
    assert (editor.repo / "new.txt").read_text() == "a\nB\n"
    assert "R100\told.txt\tnew.txt" in git(
        editor.repo, "diff", "--cached", "--name-status"
    )

    git(editor.repo, "commit", "-qm", "rename")
    commit_file(editor.repo, "README.md", "changed\n", "Second")
    second = git(editor.repo, "rev-parse", "HEAD").strip()
    git(editor.repo, "reset", "-q", "--soft", "HEAD^")
    args = await editor.patch_args(
        "README.md", "@@ -1 +1 @@\n-# test\n+changed\n", old_path="README.md"
    )
    git(editor.repo, "reset", "-q", "--soft", second)
    assert (await editor.op("unstage_patch", **args))["code"] == "stale_document"
    assert editor.index("README.md") == "changed\n"


async def test_patches_and_paths_fail_closed(
    editor: Editor, tmp_path_factory: pytest.TempPathFactory
) -> None:
    (editor.repo / "README.md").write_text("changed\n")
    (editor.repo / "victim").write_text("secret\n")
    args, failed = await editor.patch(
        "stage_patch", "README.md", "@@ -1 +1 @@\n-wrong\n+new\n"
    )
    assert failed["code"] == "patch_failed"
    for smuggled in (
        "diff --git a/other b/other\n",
        "--- a/victim\n+++ b/victim\n@@ -1 +1 @@\n-secret\n+overwritten\n",
    ):
        args["patch"] = "@@ -1 +1 @@\n-# test\n+new\n" + smuggled
        assert (await editor.op("stage_patch", **args))["code"] == "invalid_argument"
    assert editor.index("README.md") == "# test\n"
    assert (editor.repo / "victim").read_text() == "secret\n"

    for path in ("../../outside", ".git/config", "/etc/passwd"):
        assert not (await editor.op("file_content", path=path, revision="index"))["ok"]
    outside = tmp_path_factory.mktemp("outside") / "secret.txt"
    outside.write_text("outside secret\n")
    (editor.repo / "escape").symlink_to(outside)
    failed = await editor.op("file_content", path="escape", revision="worktree")
    assert failed["code"] == "unsafe_path"
    assert "outside secret" not in str(failed)


async def test_paths_stay_exact_and_literal(editor: Editor) -> None:
    exact = " leading and trailing "
    commit_file(editor.repo, exact, "original\n", "padded")
    commit_file(editor.repo, exact.strip(), "sibling\n", "sibling")
    (editor.repo / exact).write_text("edited\n")
    (editor.repo / ":(glob)*").write_text("literal target\n")
    (editor.repo / "README.md").write_text("unrelated edit\n")

    assert (await editor.content(exact))["content"] == "original\n"
    assert (await editor.content(exact, "worktree"))["content"] == "edited\n"
    assert (
        await editor.patch("stage_patch", exact, "@@ -1 +1 @@\n-original\n+edited\n")
    )[1]["ok"]
    assert editor.index(exact) == "edited\n"
    assert editor.index(exact.strip()) == "sibling\n"
    assert (await editor.op("unstage", paths=[exact]))["ok"]
    assert editor.index(exact) == "original\n"
    assert (await editor.op("stage", paths=[":(glob)*"]))["ok"]
    assert editor.index(":(glob)*") == "literal target\n"
    assert editor.index("README.md") == "# test\n"

    (editor.root / " padded ").write_text("exact file\n")
    (editor.root / " padded").write_text("must stay unchanged\n")
    opened = await editor.files.read_editor_file(
        editor.workspace_id, "/workspace/ padded "
    )
    assert opened["content"] == "exact file\n"
    saved = await editor.files.save_editor_file(
        editor.workspace_id, "/workspace/ padded ", "changed\n", opened["revision"]
    )
    assert saved["ok"]
    assert (editor.root / " padded ").read_text() == "changed\n"
    assert (editor.root / " padded").read_text() == "must stay unchanged\n"


async def test_a_guest_that_never_answers_blocks_only_its_own_saves(
    tmp_path: Path,
) -> None:
    reached, slow, other = asyncio.Event(), uuid.uuid4(), uuid.uuid4()

    class SilentGuest(EditorRuntime):
        async def exec_command_wait(
            self, instance_id, command, workdir=None, env=None, *, max_output: int
        ):
            reached.set()
            await asyncio.Event().wait()
            raise AssertionError

    runtimes = {slow: SilentGuest(tmp_path), other: EditorRuntime(tmp_path)}
    files = FileManager(
        WorkspaceTargets(
            lambda workspace: WorkspaceInfo(workspace, str(workspace), "running"),
            runtimes.__getitem__,
        )
    )
    stuck = asyncio.create_task(
        files.save_editor_file(slow, "/workspace/a.txt", "a", "missing")
    )
    try:
        await asyncio.wait_for(reached.wait(), 5)
        saved = await asyncio.wait_for(
            files.save_editor_file(other, "/workspace/a.txt", "a", "missing"), 5
        )
        assert saved["ok"]
        assert not stuck.done()
    finally:
        stuck.cancel()
        await asyncio.gather(stuck, return_exceptions=True)


async def test_save_preserves_encoding_and_mode_and_rejects_stale_writes(
    editor: Editor,
) -> None:
    files, workspace_id = editor.files, editor.workspace_id
    path = editor.root / "script.sh"
    path.write_bytes("#!/bin/sh\r\necho ä\r\n".encode())
    path.chmod(0o751)
    opened = await files.read_editor_file(workspace_id, "/workspace/script.sh")
    assert opened["content"] == "#!/bin/sh\r\necho ä\r\n"

    saved = await files.save_editor_file(
        workspace_id,
        "/workspace/script.sh",
        "#!/bin/sh\r\necho ö\r\n",
        opened["revision"],
    )

    assert saved["ok"]
    assert path.read_bytes() == "#!/bin/sh\r\necho ö\r\n".encode()
    assert path.stat().st_mode & 0o777 == 0o751
    stale = await files.save_editor_file(
        workspace_id, "/workspace/script.sh", "do not overwrite", opened["revision"]
    )
    assert stale["code"] == "stale_document"
    created = await files.save_editor_file(
        workspace_id, "/workspace/new.txt", "", "missing"
    )
    assert created["ok"]
    assert (editor.root / "new.txt").read_bytes() == b""

    (editor.root / "file").write_text("original\n")
    revision = (await files.read_editor_file(workspace_id, "/workspace/file"))[
        "revision"
    ]
    results = await asyncio.gather(
        *(
            files.save_editor_file(workspace_id, "/workspace/file", text, revision)
            for text in ("first\n", "second\n")
        )
    )
    assert sorted(str(r.get("ok") or r.get("code")) for r in results) == [
        "True",
        "stale_document",
    ]
    assert not list(editor.root.glob(".opencuria-editor-*"))


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"\x00binary", "binary_file"),
        (b"\xff", "binary_file"),
        (b"x" * (5 * 1024 * 1024 + 1), "file_too_large"),
    ],
    ids=["nul", "invalid-utf8", "too-large"],
)
async def test_read_never_returns_partial_or_binary_text(
    editor: Editor, data: bytes, code: str
) -> None:
    (editor.root / "file").write_bytes(data)
    result = await editor.files.read_editor_file(editor.workspace_id, "/workspace/file")
    assert result["code"] == code
    assert "content" not in result
