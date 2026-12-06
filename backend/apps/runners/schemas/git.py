"""Git and editor REST schemas."""

from __future__ import annotations

import json
from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, Field, field_validator, model_validator

from apps.runners.domain.git_validation import (
    validate_branch,
    validate_git_args,
    validate_repo_path,
)

#: Git mutations accepted by POST /git/operation/; reads have GET endpoints.
GitOperation = Literal[
    "stage_patch",
    "unstage_patch",
    "discard_patch",
    "stage",
    "unstage",
    "discard",
    "commit",
    "fetch",
    "pull",
    "push",
    "sync",
    "checkout_branch",
    "checkout_commit",
    "checkout_remote_branch",
    "create_branch",
    "rename_branch",
    "delete_branch",
    "merge_into_current",
    "merge_current_into",
    "merge_abort",
    "stash_apply",
    "stash_pop",
    "stash_drop",
    "stash_branch",
]


class GitRepoQuery(Schema):
    """Validated repository path shared by Git reads and mutations."""

    model_config = ConfigDict(extra="forbid")

    repo_path: str = Field(..., max_length=512)

    @field_validator("repo_path")
    @classmethod
    def _check_repo_path(cls, value: str) -> str:
        return validate_repo_path(value)


#: Largest editor document in UTF-8 bytes; the runner enforces the same limit.
EDITOR_MAX_BYTES = 5 * 1024 * 1024


#: Largest JSON-escaped editor document, so the relayed save fits one
#: Socket.IO frame (``common.realtime.SOCKETIO_MAX_FRAME_BYTES``).
EDITOR_MAX_ENCODED_BYTES = 12 * 1024 * 1024


class EditorFileWriteIn(Schema):
    """Complete text and the revision the editor originally read."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=4096)
    content: str = Field(..., max_length=EDITOR_MAX_BYTES)
    expected_revision: str = Field(..., min_length=7, max_length=64)

    @field_validator("content")
    @classmethod
    def _check_content_size(cls, value: str) -> str:
        if len(value.encode("utf-8", errors="surrogatepass")) > EDITOR_MAX_BYTES:
            raise ValueError("File content exceeds 5 MiB")
        if len(json.dumps(value)) > EDITOR_MAX_ENCODED_BYTES:
            raise ValueError("File content is too large to save")
        return value


class GitHistoryPage(Schema):
    """Raw paging query params of the commit history; GitHistoryQuery checks them."""

    history_limit: int = 50
    history_skip: int = 0
    branch: str | None = None


class GitHistoryQuery(GitRepoQuery):
    """Query params for GET /git/history (paged per-repo commit history)."""

    history_limit: int = Field(default=50, ge=1, le=500)
    history_skip: int = Field(default=0, ge=0)
    branch: str | None = Field(default=None, max_length=255)

    @field_validator("branch")
    @classmethod
    def _check_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_branch(value)


class GitOperationIn(GitRepoQuery):
    """Typed Git mutation request for POST /git/operation/.

    ``operation`` is a strict whitelist literal; all other fields are
    explicit and individually length-capped. Unknown keys are rejected
    (``extra='forbid'``). In particular there is no ``args`` dict and no
    ``env`` field. Commit identity (``author_*``) is never accepted from
    the client; the service injects it from ``request.user``. The webapp
    sends a plain ``message`` (no ``message_b64`` public API).
    """

    operation: GitOperation
    path: str | None = Field(default=None, max_length=1024)
    patch: str | None = Field(default=None, max_length=200 * 1024)
    expected_index_revision: str | None = Field(default=None, max_length=64)
    expected_worktree_revision: str | None = Field(default=None, max_length=64)
    expected_head_revision: str | None = Field(default=None, max_length=64)
    old_path: str | None = Field(default=None, max_length=1024)
    paths: list[str] | None = Field(default=None, max_length=256)
    message: str | None = Field(default=None, max_length=10000)
    branch: str | None = Field(default=None, max_length=255)
    commit: str | None = Field(default=None, max_length=64)
    target: str | None = Field(default=None, max_length=255)
    new_branch: str | None = Field(default=None, max_length=255)
    old_branch: str | None = Field(default=None, max_length=255)
    start_point: str | None = Field(default=None, max_length=255)
    remote: str | None = Field(default=None, max_length=255)
    remote_ref: str | None = Field(default=None, max_length=255)
    local_name: str | None = Field(default=None, max_length=255)
    checkout: bool | None = None
    set_upstream: bool | None = None
    stash: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def _check_operation_fields(self) -> GitOperationIn:
        """Apply the same operation rules as internal runner dispatch."""
        args = self.model_dump(
            exclude={"operation", "repo_path"}, exclude_unset=True, exclude_none=True
        )
        for key, value in validate_git_args(self.operation, args).items():
            setattr(self, key, value)
        return self
