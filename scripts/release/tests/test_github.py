"""Tests for GitHub's API; with gh installed also through the real program."""

import json
import os
import shutil
import socketserver
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from release import tools
from release.github import GitHub
from release.tests.fakes import REPOSITORY, FakeGitHub, FakeRegistry, Programs
from release.tools import ReleaseError
from release.versions import required
from repo_rules.repository import run_program

V1, DEV = required("1.0"), required("1.1-dev.3")


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """api.github.com and uploads.github.com on a socket gh is told to use."""

    daemon_threads = True

    def __init__(self, path, fake):
        super().__init__(str(path), _Handler)
        self.fake = fake


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b""
        while size := int(self.rfile.readline(), 16):
            body += self.rfile.read(size + 2)[:-2]
        self.rfile.readline()
        return body

    def _handle(self):
        assert isinstance(self.server, _Server)
        if self.headers["Authorization"] != "token throwaway":
            return 401, {"message": "Bad credentials"}
        if "/assets?" in self.path and "Content-Length" not in self.headers:
            return 411, {"message": "Length Required"}
        return self.server.fake.handle(self.command, self.path, self._body())

    def _answer(self):
        status, answer = self._handle()
        binary = isinstance(answer, bytes)
        data = answer if binary else json.dumps(answer).encode()
        self.send_response(status)
        kind = "application/octet-stream" if binary else "application/json"
        self.send_header("Content-Type", kind)
        if isinstance(answer, list) and len(answer) == 100:
            url = f"https://api.github.com{self.path}&page=2"
            self.send_header("Link", f'<{url}>; rel="next"')
        if status != 204:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if status != 204:
            self.wfile.write(data)

    def address_string(self):
        return "socket"

    def log_request(self, code="-", size="-"):
        pass


for _method in ("GET", "POST", "PATCH", "DELETE"):
    setattr(_Handler, f"do_{_method}", _Handler._answer)


@pytest.fixture(params=["fake", "gh"])
def fake(request, world, monkeypatch, tmp_path):
    """Answer requests of a stand-in, and of the real gh over a socket."""
    if request.param == "fake":
        yield world.github
        return
    if shutil.which("gh") is None and "CI" not in os.environ:
        pytest.skip("gh is not installed")
    path = tmp_path / "s"
    server = _Server(path, world.github)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "gh").mkdir()
    (tmp_path / "gh/config.yml").write_text(f"http_unix_socket: {path}\n")
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path / "gh"))
    monkeypatch.setenv("GH_TOKEN", "throwaway")
    monkeypatch.setattr(tools, "run_program", run_program)
    yield world.github
    server.shutdown()
    server.server_close()


@pytest.fixture
def github(fake):
    return GitHub(REPOSITORY)


def test_a_draft_is_filled_published_and_deleted(world, fake, github, tmp_path):
    draft = github.create_draft(V1, "notes")
    assert (draft.version, draft.draft, draft.notes) == (V1, True, "notes")
    assert github.releases() == [draft]

    file = tmp_path / "release.json"
    file.write_bytes(b"\x00binary\n")
    github.replace_files(draft, {"release.json": file})
    (asset,) = github.refresh(draft).assets
    assert (asset.name, asset.size, asset.uploaded) == ("release.json", 8, True)
    assert github.download(github.refresh(draft), "release.json") == b"\x00binary\n"

    file.write_text("newer")
    github.replace_files(github.refresh(draft), {"release.json": file})
    assert github.download(github.refresh(draft), "release.json") == b"newer"

    world.project.git.push_tag(V1, world.head)
    assert github.published(V1) is None
    github.publish(draft)
    (release,) = github.releases()
    assert not release.draft
    assert github.published(V1) == release
    assert fake.latest == release.number
    assert fake.releases[release.number]["prerelease"] is False

    github.change(release, body="other notes")
    assert github.refresh(release).notes == "other notes"
    github.delete(release)
    github.delete(release)
    assert github.releases() == []


def test_a_dev_release_is_a_preview_and_never_the_latest(world, fake, github):
    world.project.git.push_tag(DEV, world.head)

    github.publish(github.create_draft(DEV, ""))

    (data,) = fake.releases.values()
    assert (data["prerelease"], data["draft"], fake.latest) == (True, False, None)


def test_every_page_of_a_list_is_read_and_foreign_releases_are_skipped(fake, github):
    for number in range(1, 103):
        github_release = {"id": number, "tag_name": f"v1.{number}", "body": None}
        fake.releases[number] = {**github_release, "draft": False, "assets": []}
    fake.releases[103] = {**fake.releases[1], "id": 103, "tag_name": "nightly"}

    releases = github.releases()

    assert [release.number for release in releases] == list(range(1, 103))
    assert releases[0].notes == ""


@pytest.mark.parametrize("account", ["User", "Organization"])
def test_packages_are_listed_and_deleted_wherever_the_owner_keeps_them(
    fake, github, account
):
    fake.account = account
    number = fake.package("backend", "sha256:1", ["1.0", "abc"])
    fake.package("backend", "sha256:2", [])

    first, second = github.package_versions("backend")
    assert (first.number, first.digest, first.tags) == (
        number,
        "sha256:1",
        {"1.0", "abc"},
    )
    assert second.tags == frozenset()
    assert datetime.now(UTC) - second.changed_at < timedelta(minutes=5)

    github.delete_package_version("backend", number)
    github.delete_package_version("backend", number)
    assert [v.digest for v in github.package_versions("backend")] == ["sha256:2"]


def test_what_github_refuses_is_an_error_with_its_reason(world, github):
    draft = github.create_draft(V1, "")

    with pytest.raises(ReleaseError, match="would tag the default branch"):
        github.publish(draft)
    with pytest.raises(ReleaseError, match=r"1\.0 has no release\.json"):
        github.download(draft, "release.json")


@pytest.mark.parametrize("answer", ['{"message": "x"}', "[]", "[[1]]", "null"])
def test_an_answer_of_another_shape_is_an_error(monkeypatch, answer):
    programs = Programs(FakeGitHub(Path()), FakeRegistry())
    result = programs._result([], 0, answer.encode())
    monkeypatch.setattr(tools, "run_program", lambda *_: result)
    monkeypatch.setattr(tools.shutil, "which", lambda name: name)

    if answer == "[]":
        assert GitHub(REPOSITORY).releases() == []
        return
    with pytest.raises(ReleaseError, match="GitHub returned"):
        GitHub(REPOSITORY).releases()
