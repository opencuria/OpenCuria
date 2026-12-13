"""REST adapter of workspace files: API key scopes, refusals and bodies."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from apps.accounts.models import APIKeyPermission
from apps.workspace_files import api as files_api
from apps.workspace_files.services.files import GitFileSide
from apps.workspace_files.services.tokens import UploadTarget
from apps.workspace_files.services.transfers import (
    FileAccessError,
    FileLink,
    FileLinks,
    UploadLink,
)
from tests.apps.workspace_files.conftest import FileWorld

pytestmark = pytest.mark.django_db(transaction=True)

READ = APIKeyPermission.WORKSPACES_READ.value
GIT_READ = APIKeyPermission.WORKSPACES_GIT_READ.value
UPDATE = APIKeyPermission.WORKSPACES_UPDATE.value


@dataclass
class StubFileService:
    """Records the calls of the adapter and answers or refuses them."""

    error: FileAccessError | None = None
    calls: list[tuple[str, Any, dict[str, Any]]] = field(default_factory=list)

    def _answer(self, name: str, argument: Any, context: dict[str, Any]) -> None:
        self.calls.append((name, argument, context))
        if self.error is not None:
            raise self.error

    async def links(
        self, workspace_id: uuid.UUID, paths: list[str], **context: Any
    ) -> FileLinks:
        self._answer("links", (workspace_id, paths), context)
        return FileLinks(
            files=[FileLink(path=path, name=path.rsplit("/", 1)[-1]) for path in paths],
            expires_at=1234,
        )

    async def git_link(
        self, workspace_id: uuid.UUID, side: GitFileSide, **context: Any
    ) -> FileLinks:
        self._answer("git_link", (workspace_id, side), context)
        return FileLinks(
            files=[FileLink(path=side.path, name="a.py", object_id="ab" * 20)],
            expires_at=99,
        )

    async def create_upload(
        self, workspace_id: uuid.UUID, target: UploadTarget, **context: Any
    ) -> UploadLink:
        self._answer("create_upload", (workspace_id, target), context)
        return UploadLink(
            upload_url="/workspace-files/upload/t", expires_at=7, max_bytes=9
        )


@pytest.fixture
def stub(file_world: FileWorld, monkeypatch) -> StubFileService:
    service = StubFileService()
    monkeypatch.setattr(files_api, "get_workspace_file_service", lambda: service)
    return service


def post_links(world: FileWorld, permissions: list[str], *paths: str):
    return world.client(permissions=permissions).post(
        f"/api/v1/workspaces/{world.workspace.id}/files/links/",
        data=json.dumps({"paths": list(paths)}),
        content_type="application/json",
    )


def get_git_link(world: FileWorld, permissions: list[str], **query: str):
    return world.client(permissions=permissions).get(
        f"/api/v1/workspaces/{world.workspace.id}/git/file-link/",
        {"repo_path": "/workspace/repo", "path": "src/a.py", **query},
    )


def post_upload(world: FileWorld, permissions: list[str], **body: Any):
    return world.client(permissions=permissions).post(
        f"/api/v1/workspaces/{world.workspace.id}/files/uploads/",
        data=json.dumps(
            {"directory": "/workspace", "filename": "a.txt", "size": 3, **body}
        ),
        content_type="application/json",
    )


def test_links_pass_the_caller_and_return_every_link(file_world, stub):
    response = post_links(file_world, [READ], "/workspace/a.txt", "/workspace/b")
    assert response.status_code == 200
    body = response.json()
    assert body["expires_at"] == 1234
    assert [link["path"] for link in body["files"]] == [
        "/workspace/a.txt",
        "/workspace/b",
    ]
    name, (workspace_id, paths), context = stub.calls[0]
    assert (name, workspace_id, paths) == (
        "links",
        file_world.workspace.id,
        ["/workspace/a.txt", "/workspace/b"],
    )
    assert context["user"].id == file_world.owner.id
    assert context["organization_id"] == file_world.org.id


def test_git_links_default_to_the_index(file_world, stub):
    response = get_git_link(file_world, [GIT_READ])
    assert response.status_code == 200
    assert response.json()["files"][0]["object_id"] == "ab" * 20
    side = stub.calls[0][1][1]
    assert side == GitFileSide(
        repo_path="/workspace/repo", path="src/a.py", revision="index"
    )
    get_git_link(file_world, [GIT_READ], revision="head")
    assert stub.calls[1][1][1].revision == "head"


def test_upload_links_pass_the_target_and_return_the_url(file_world, stub):
    response = post_upload(file_world, [UPDATE], conflict="replace")
    assert response.status_code == 200
    assert response.json() == {
        "upload_url": "/workspace-files/upload/t",
        "expires_at": 7,
        "max_bytes": 9,
    }
    assert stub.calls[0][1][1] == UploadTarget("/workspace", "a.txt", 3, "replace")


def post_one_link(world: FileWorld, permissions: list[str]):
    return post_links(world, permissions, "/workspace/a")


@pytest.mark.parametrize(
    ("call", "needed", "granted"),
    [
        (post_one_link, READ, [UPDATE, GIT_READ]),
        (get_git_link, GIT_READ, [READ, UPDATE]),
        (post_upload, UPDATE, [READ, GIT_READ]),
    ],
)
def test_each_endpoint_needs_its_api_key_scope(file_world, stub, call, needed, granted):
    denied = call(file_world, granted)
    assert denied.status_code == 403
    assert needed in denied.json()["detail"]
    assert stub.calls == []
    assert call(file_world, [needed]).status_code == 200


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, 400),
        (403, 403),
        (404, 404),
        (409, 409),
        (413, 413),
        (503, 503),
        (416, 503),
        (500, 503),
    ],
)
def test_refusals_keep_their_status_or_become_unavailable(
    file_world, stub, status, expected
):
    stub.error = FileAccessError(status, "some_code", "Some reason.")
    for response in (
        post_links(file_world, [READ], "/workspace/a"),
        get_git_link(file_world, [GIT_READ]),
        post_upload(file_world, [UPDATE]),
    ):
        assert response.status_code == expected
        body = response.json()
        assert (body["detail"], body["code"]) == ("Some reason.", "some_code")
