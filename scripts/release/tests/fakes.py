"""GitHub and the container registry in memory, behind the programs that reach them.

``Programs`` stands in for the one function that starts programs: ``gh`` and
``docker`` are answered here, git and openssl are the real ones. It can cut a run
off at any change it makes, which is how a cancelled CI job looks.
"""

import argparse
import hashlib
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from repo_rules.repository import run_program

REPOSITORY = "opencuria/OpenCuria"
Data = dict[str, Any]
Answer = tuple[int, Any]


class CutError(Exception):
    """The job was cancelled."""


def digest_of(text: str) -> str:
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


@dataclass
class FakeGitHub:
    """The REST API as ``release.github`` uses it."""

    origin: Path
    releases: dict[int, Data] = field(default_factory=dict)
    contents: dict[int, bytes] = field(default_factory=dict)
    packages: dict[str, dict[int, Data]] = field(default_factory=dict)
    #: The digests of the package versions somebody deleted.
    deleted: set[str] = field(default_factory=set)
    latest: int | None = None
    account: str = "User"
    #: Called before a draft is stored: what another run does at the same time.
    before_create: Callable[[], None] = lambda: None
    #: What the list of releases shows while it lags behind.
    listed: list[Data] | None = None
    numbers: int = 0

    def number(self) -> int:
        self.numbers += 1
        return self.numbers

    def package(self, name: str, digest: str, tags: list[str]) -> int:
        number = self.number()
        self.packages.setdefault(name, {})[number] = {
            "id": number,
            "name": digest,
            "metadata": {"container": {"tags": tags}},
            "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        return number

    def handle(self, method: str, url: str, body: bytes = b"") -> Answer:
        """Answer a request like api.github.com and uploads.github.com."""
        parts = urlsplit(url)
        path = parts.path.strip("/")
        for route, handler in self.ROUTES:
            match = re.fullmatch(route, f"{method} {path}")
            if match:
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                return handler(self, *match.groups(), body=body, query=query)
        return 404, {"message": "Not Found"}

    def _list(self, *, body, query) -> Answer:
        shown = self.releases.values() if self.listed is None else self.listed
        return self._page(list(shown)[::-1], query)

    @staticmethod
    def _page(items: list[Data], query: dict[str, str]) -> Answer:
        size, page = int(query.get("per_page", 30)), int(query.get("page", 1))
        return 200, items[(page - 1) * size : page * size]

    def _create(self, *, body, query) -> Answer:
        self.before_create()
        fields = json.loads(body)
        number = self.number()
        release = {"id": number, "assets": [], "make_latest": None, **fields}
        self.releases[number] = release
        return 201, release

    def _get(self, number, *, body, query) -> Answer:
        release = self.releases.get(int(number))
        return (200, release) if release else (404, {"message": "Not Found"})

    def _of_tag(self, tag, *, body, query) -> Answer:
        for release in self.releases.values():
            if release["tag_name"] == tag and not release["draft"]:
                return 200, release
        return 404, {"message": "Not Found"}

    def _change(self, number, *, body, query) -> Answer:
        release = self.releases[int(number)]
        fields = json.loads(body)
        latest = fields.pop("make_latest", None)
        if fields.get("draft") is False and not self._has_tag(release["tag_name"]):
            return 422, {"message": "GitHub would tag the default branch"}
        release.update(fields)
        if latest == "true":
            self.latest = release["id"]
        return 200, release

    def _has_tag(self, tag: str) -> bool:
        argv = ["git", "-C", str(self.origin), "rev-parse", "-q", "--verify", tag]
        return run_program(argv).returncode == 0

    def _delete(self, number, *, body, query) -> Answer:
        gone = self.releases.pop(int(number), None)
        return (204, None) if gone else (404, {"message": "Not Found"})

    def _upload(self, number, *, body, query) -> Answer:
        release = self.releases[int(number)]
        if any(asset["name"] == query["name"] for asset in release["assets"]):
            return 422, {"message": "already_exists"}
        asset: Data = {
            "id": self.number(),
            "name": query["name"],
            "size": len(body),
            "digest": f"sha256:{hashlib.sha256(body).hexdigest()}",
            "state": "uploaded",
        }
        release["assets"].append(asset)
        self.contents[asset["id"]] = body
        return 201, asset

    def _download(self, number, *, body, query) -> Answer:
        return 200, self.contents[int(number)]

    def _delete_asset(self, number, *, body, query) -> Answer:
        for release in self.releases.values():
            for asset in release["assets"]:
                if asset["id"] == int(number):
                    release["assets"].remove(asset)
                    return 204, None
        return 404, {"message": "Not Found"}

    def _account(self, *, body, query) -> Answer:
        return 200, {"type": self.account}

    def _versions(self, kind, name, *, body, query) -> Answer:
        if (kind == "orgs") != (self.account == "Organization"):
            return 404, {"message": "Not Found"}
        return self._page(list(self.packages.get(name, {}).values()), query)

    def _delete_version(self, kind, name, number, *, body, query) -> Answer:
        gone = self.packages[name].pop(int(number), None)
        if gone is None:
            return 404, {"message": "Not Found"}
        self.deleted.add(gone["name"])
        return 204, None

    _R = f"repos/{REPOSITORY}/releases"
    _P = r"(users|orgs)/opencuria/packages/container/([\w-]+)/versions"
    ROUTES = (
        (f"GET {_R}", _list),
        (f"POST {_R}", _create),
        (rf"GET {_R}/(\d+)", _get),
        (rf"GET {_R}/tags/([\w.-]+)", _of_tag),
        (rf"PATCH {_R}/(\d+)", _change),
        (rf"DELETE {_R}/(\d+)", _delete),
        (rf"POST {_R}/(\d+)/assets", _upload),
        (rf"GET {_R}/assets/(\d+)", _download),
        (rf"DELETE {_R}/assets/(\d+)", _delete_asset),
        ("GET users/opencuria", _account),
        (f"GET {_P}", _versions),
        (rf"DELETE {_P}/(\d+)", _delete_version),
    )


@dataclass
class FakeRegistry:
    """ghcr.io/opencuria: pushed images by digest and what the tags name."""

    images: dict[str, Data] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)
    #: The manifests that are gone: ``Programs`` shares those of GitHub's packages.
    deleted: set[str] = field(default_factory=set)

    def push(self, name: str, version: str, revision: str) -> str:
        """Push an image as the build jobs do and return its digest."""
        key = f"{name} {version} {revision}"
        digest = digest_of(key)
        self.images[digest] = {
            "parts": [digest_of(f"{key} {part}") for part in ("amd64", "arm64")],
            "labels": {
                "org.opencontainers.image.version": version,
                "org.opencontainers.image.revision": revision,
            },
        }
        return digest

    def digest(self, reference: str) -> str | None:
        name = reference.removeprefix("ghcr.io/opencuria/")
        digest = name.partition("@")[2] or self.tags.get(name, "")
        known = digest in self.images and digest not in self.deleted
        return digest if known else None

    def inspect(self, reference: str) -> str | None:
        """Return what ``imagetools inspect`` prints for both formats we ask for.

        It reads every manifest of an index and fails when one of them is gone.
        """
        digest = self.digest(reference)
        if digest is None or self.deleted & {*self.images[digest]["parts"]}:
            return None
        image = self.images[digest]
        platform = {"config": {"Labels": image["labels"]}}
        document = {
            "manifest": {
                "digest": digest,
                "manifests": [{"digest": part} for part in image["parts"]],
            },
            "platforms": {"linux/amd64": platform, "linux/arm64": platform},
        }
        return json.dumps(document)


@dataclass
class Programs:
    """Runs a program; see the module docstring."""

    github: FakeGitHub
    registry: FakeRegistry
    #: Every change that reached GitHub, the registry or the remote repository.
    changes: list[str] = field(default_factory=list)
    #: Cut off at the change with this number, before or after it took effect.
    cut_at: int | None = None
    cut_after: bool = False
    #: Requests that fail as if the network did, by the text they contain.
    failing: dict[str, int] = field(default_factory=dict)

    def __post_init__(self):
        self.registry.deleted = self.github.deleted

    def __call__(self, argv, root=None, stdin=None):
        program = Path(argv[0]).name
        call = " ".join([program, *argv[1:]])
        for text, times in self.failing.items():
            if text in call and times > 0:
                self.failing[text] -= 1
                return self._result(argv, 1, b"", b"connection reset")
        if not self._is_change(argv):
            return self._run(program, argv, root, stdin)
        number = len(self.changes)
        self.changes.append(call)
        if number == self.cut_at and not self.cut_after:
            raise CutError(call)
        result = self._run(program, argv, root, stdin)
        if number == self.cut_at:
            raise CutError(call)
        return result

    @staticmethod
    def _is_change(argv) -> bool:
        words = set(argv)
        return bool(words & {"POST", "PATCH", "DELETE", "push", "create"})

    @staticmethod
    def _result(argv, code, stdout, stderr=b""):
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    def _run(self, program, argv, root, stdin):
        if program == "gh":
            return self._gh(argv, stdin)
        if program == "docker":
            return self._docker(argv)
        return run_program(argv, root, stdin)

    def _gh(self, argv, stdin):
        parser = argparse.ArgumentParser(exit_on_error=False)
        parser.add_argument("api", choices=["api"])
        parser.add_argument("--method", default="GET")
        parser.add_argument("-H", action="append", default=[])
        parser.add_argument("--input")
        parser.add_argument("--paginate", action="store_true")
        parser.add_argument("--slurp", action="store_true")
        parser.add_argument("path")
        options = parser.parse_args(argv[1:])
        body = b""
        if options.input:
            body = stdin if options.input == "-" else Path(options.input).read_bytes()
        pages = []
        while True:
            glue = "&" if "?" in options.path else "?"
            page = f"{glue}page={len(pages) + 1}" if options.paginate else ""
            status, answer = self.github.handle(
                options.method, options.path + page, body
            )
            if status >= 400:
                text = f"gh: {answer['message']} (HTTP {status})"
                return self._result(argv, 1, json.dumps(answer).encode(), text.encode())
            if not options.paginate:
                break
            pages.append(answer)
            if len(answer) < 100:
                answer = pages
                break
        if isinstance(answer, bytes):
            return self._result(argv, 0, answer)
        return self._result(argv, 0, json.dumps(answer).encode() if answer else b"")

    def _docker(self, argv):
        assert argv[1:3] == ["buildx", "imagetools"]
        if argv[3] == "inspect":
            assert argv[5] == "--format"
            found = self.registry.inspect(argv[4])
            if found is None:
                return self._result(
                    argv, 1, b"", f"ERROR: {argv[4]}: not found".encode()
                )
            return self._result(argv, 0, found.encode())
        assert argv[3] == "create"
        *options, source = argv[4:]
        digest = self.registry.digest(source)
        if digest is None:
            return self._result(argv, 1, b"", f"ERROR: {source}: not found".encode())
        for flag, tag in zip(options[::2], options[1::2], strict=True):
            assert flag == "-t"
            self.registry.tags[tag.removeprefix("ghcr.io/opencuria/")] = digest
        return self._result(argv, 0, b"")
