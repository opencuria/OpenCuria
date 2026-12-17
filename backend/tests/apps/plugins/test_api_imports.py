"""Skill and Claude Code plugin imports over REST (GitHub, skills.sh and ZIP).

Imports read archives in memory and return editor values without saving a
plugin; only the skill files are stored, by content hash. GitHub is faked at
the public egress boundary with an in-memory tarball pinned to a commit.
Unreadable sources answer 400 ``import_failed`` with a message safe to show.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import stat
import tarfile
import zipfile
from dataclasses import dataclass, field

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.plugins import api as plugins_api
from apps.plugins.models import Plugin, SkillBlob
from apps.plugins.services import egress
from tests.apps.plugins.api_fixtures import api_context, post_json
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(plugins_api)

SKILLS = "/api/v1/plugins/skills/import/"
ZIP = "/api/v1/plugins/skills/import/zip/"
PLUGIN = "/api/v1/plugins/import/"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
REVIEW = b"""---
name: review
description: Review pull requests.
license: MIT
allowed-tools: Bash(git diff:*)
metadata:
  author: acme
---
# Review

Run scripts/lint.sh first.
"""
LINT = b"#!/bin/sh\nexit 0\n"
NOTES = b"# Notes\n\nTake notes.\n"


@dataclass
class GitHub:
    """A fake of the public egress: one tarball (or status) for every URL."""

    files: dict[str, bytes] = field(default_factory=dict[str, bytes])
    status: int = 200
    urls: list[str] = field(default_factory=list[str])

    def get(
        self, url: str, *, max_bytes: int = 0, seconds: float = 0.0
    ) -> egress.EgressResponse:
        self.urls.append(url)
        return egress.EgressResponse(
            status=self.status, url=url, body=tarball(self.files)
        )


def tarball(files: dict[str, bytes]) -> bytes:
    """A GitHub codeload tarball: one top folder, the commit as pax comment."""
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer,
        mode="w:gz",
        format=tarfile.PAX_FORMAT,
        pax_headers={"comment": COMMIT},
    ) as archive:
        for path, data in files.items():
            info = tarfile.TarInfo(f"acme-skills-{COMMIT[:7]}/{path}")
            info.size = len(data)
            info.mode = 0o755 if path.endswith(".sh") else 0o644
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def zipped(files: dict[str, bytes], *, executable: frozenset[str] = frozenset()) -> str:
    """A base64 ZIP upload; *executable* paths carry the Unix exec bit."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, data in files.items():
            info = zipfile.ZipInfo(path)
            mode = 0o755 if path in executable else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data)
    return base64.b64encode(buffer.getvalue()).decode()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(egress, "get", fake.get)
    return fake


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- Skills from GitHub and skills.sh -----------------------------------------------


def test_a_repository_import_returns_pinned_drafts_and_stores_files(
    client: Client, github: GitHub
):
    github.files = {
        "README.md": b"# Acme skills",
        "skills/review/SKILL.md": REVIEW,
        "skills/review/scripts/lint.sh": LINT,
        "skills/notes/SKILL.md": NOTES,
    }
    ctx = api_context(role=MembershipRole.MEMBER)
    plugins = Plugin.objects.count()

    response = post_json(client, SKILLS, ctx["headers"], {"source": "acme/skills"})

    assert response.status_code == 200, response.content
    assert github.urls == ["https://codeload.github.com/acme/skills/tar.gz/HEAD"]
    tree = f"https://github.com/acme/skills/tree/{COMMIT}"
    assert response.json() == {
        "skills": [
            {
                "name": "notes",
                "description": "Notes",
                "body": "# Notes\n\nTake notes.",
                "license": "",
                "compatibility": "",
                "metadata": {},
                "allowed_tools": "",
                "source_url": f"{tree}/skills/notes",
                "files": [],
            },
            {
                "name": "review",
                "description": "Review pull requests.",
                "body": "# Review\n\nRun scripts/lint.sh first.",
                "license": "MIT",
                "compatibility": "",
                "metadata": {"author": "acme"},
                "allowed_tools": "Bash(git diff:*)",
                "source_url": f"{tree}/skills/review",
                "files": [
                    {
                        "path": "scripts/lint.sh",
                        "sha256": _sha(LINT),
                        "size": len(LINT),
                        "executable": True,
                    }
                ],
            },
        ],
        "notices": [],
    }
    assert bytes(SkillBlob.objects.get(sha256=_sha(LINT)).data) == LINT
    assert Plugin.objects.count() == plugins


@pytest.mark.parametrize(
    ("source", "url"),
    [
        pytest.param(
            "https://skills.sh/acme/skills/review",
            "https://codeload.github.com/acme/skills/tar.gz/HEAD",
            id="skills.sh",
        ),
        pytest.param(
            "https://github.com/acme/skills/tree/v2/skills/review",
            "https://codeload.github.com/acme/skills/tar.gz/v2",
            id="github-folder",
        ),
        pytest.param(
            "https://github.com/acme/skills/blob/main/skills/review/SKILL.md",
            "https://codeload.github.com/acme/skills/tar.gz/main",
            id="github-skill-file",
        ),
    ],
)
def test_a_named_skill_or_folder_imports_only_that_skill(
    client: Client, github: GitHub, source: str, url: str
):
    github.files = {
        "skills/review/SKILL.md": REVIEW,
        "skills/notes/SKILL.md": NOTES,
    }
    ctx = api_context()

    response = post_json(client, SKILLS, ctx["headers"], {"source": source})

    assert response.status_code == 200, response.content
    assert github.urls == [url]
    assert [skill["name"] for skill in response.json()["skills"]] == ["review"]


@pytest.mark.parametrize(
    ("source", "status", "files", "message"),
    [
        pytest.param(
            "https://gitlab.com/acme/skills",
            200,
            {},
            "Use a GitHub or skills.sh link",
            id="unsupported-host",
        ),
        pytest.param(
            "acme/skills",
            404,
            {},
            "Repository or branch not found",
            id="missing-repository",
        ),
        pytest.param("acme/skills", 500, {}, "GitHub answered 500", id="github-error"),
        pytest.param(
            "acme/skills",
            200,
            {"README.md": b"# Nothing"},
            "No SKILL.md found",
            id="no-skills",
        ),
        pytest.param(
            "acme/skills/unknown",
            200,
            {"skills/review/SKILL.md": REVIEW},
            "No skill named 'unknown'",
            id="unknown-skill",
        ),
    ],
)
def test_unreadable_sources_answer_import_failed(
    client: Client,
    github: GitHub,
    source: str,
    status: int,
    files: dict[str, bytes],
    message: str,
):
    github.status, github.files = status, files
    ctx = api_context()

    response = post_json(client, SKILLS, ctx["headers"], {"source": source})

    assert response.status_code == 400
    assert response.json()["code"] == "import_failed"
    assert message in response.json()["detail"]


def test_an_unreachable_github_is_an_import_failure(
    client: Client, monkeypatch: pytest.MonkeyPatch
):
    def unreachable(
        url: str, *, max_bytes: int = 0, seconds: float = 0.0
    ) -> egress.EgressResponse:
        raise egress.PublicFetchError("timed out")

    monkeypatch.setattr(egress, "get", unreachable)
    ctx = api_context()

    response = post_json(client, SKILLS, ctx["headers"], {"source": "acme/skills"})

    assert response.status_code == 400
    assert response.json()["detail"] == "GitHub could not be reached: timed out"


def test_a_too_short_source_is_refused_before_any_download(
    client: Client, github: GitHub
):
    ctx = api_context()

    response = post_json(client, SKILLS, ctx["headers"], {"source": "ab"})

    assert response.status_code == 422
    assert github.urls == []


# -- Skills from a ZIP archive ------------------------------------------------------


def test_a_zip_import_reads_skill_folders_and_skips_mac_metadata(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    archive = zipped(
        {
            "review/SKILL.md": REVIEW,
            "review/scripts/lint.sh": LINT,
            "review/assets/logo.txt": b"logo",
            "__MACOSX/review/._SKILL.md": b"\x00",
        },
        executable=frozenset({"review/scripts/lint.sh"}),
    )

    response = post_json(client, ZIP, ctx["headers"], {"content_base64": archive})

    assert response.status_code == 200, response.content
    [skill] = response.json()["skills"]
    assert (skill["name"], skill["source_url"]) == ("review", "")
    assert skill["files"] == [
        {
            "path": "assets/logo.txt",
            "sha256": _sha(b"logo"),
            "size": 4,
            "executable": False,
        },
        {
            "path": "scripts/lint.sh",
            "sha256": _sha(LINT),
            "size": len(LINT),
            "executable": True,
        },
    ]
    assert SkillBlob.objects.filter(sha256__in=[_sha(b"logo"), _sha(LINT)]).count() == 2


def test_a_zip_with_unsupported_file_names_leaves_them_out_with_a_notice(
    client: Client,
):
    ctx = api_context()
    archive = zipped({"SKILL.md": REVIEW, "notes/bad:name.txt": b"x"})

    response = post_json(client, ZIP, ctx["headers"], {"content_base64": archive})

    assert response.status_code == 200, response.content
    assert response.json()["skills"][0]["files"] == []
    assert response.json()["notices"] == [
        "review: left out 'notes/bad:name.txt' (unsupported file name)"
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        pytest.param("not base64!", "not base64 encoded", id="not-base64"),
        pytest.param(
            base64.b64encode(b"plain text").decode(),
            "not a ZIP archive",
            id="not-a-zip",
        ),
        pytest.param(
            zipped({"docs/README.md": b"# Docs"}), "holds no SKILL.md", id="no-skill"
        ),
        pytest.param(
            zipped({"SKILL.md": b"\xff\xfe broken"}),
            "SKILL.md is not UTF-8 text",
            id="not-utf8",
        ),
    ],
)
def test_unreadable_archives_answer_import_failed(
    client: Client, content: str, message: str
):
    ctx = api_context()

    response = post_json(client, ZIP, ctx["headers"], {"content_base64": content})

    assert response.status_code == 400
    assert response.json()["code"] == "import_failed"
    assert message in response.json()["detail"]


# -- Claude Code plugins -------------------------------------------------------------


def _manifest(**fields: object) -> bytes:
    return json.dumps({"name": "deployer", **fields}).encode()


def test_a_claude_code_plugin_becomes_editor_values(client: Client, github: GitHub):
    github.files = {
        ".claude-plugin/plugin.json": _manifest(
            description="Deploys apps.",
            category="deployment",
            homepage="https://acme.test",
            userConfig={
                "region": {"title": "Region", "type": "string", "required": True},
                "api_token": {"title": "Token", "sensitive": True},
            },
            hooks={"PreToolUse": []},
        ),
        ".mcp.json": json.dumps(
            {
                "mcpServers": {
                    "deploy": {
                        "command": "npx",
                        "args": ["-y", "@acme/deploy", "${user_config.region}"],
                        "env": {"TOKEN": "${user_config.api_token}"},
                    },
                    "local": {"command": "${CLAUDE_PLUGIN_ROOT}/server"},
                }
            }
        ).encode(),
        "skills/review/SKILL.md": REVIEW,
        "commands/ship.md": b"---\ndescription: Ship it.\n---\nShip $ARGUMENTS.\n",
        "bin/acme": b"#!/bin/sh\necho acme\n",
    }
    ctx = api_context(role=MembershipRole.MEMBER)

    response = post_json(client, PLUGIN, ctx["headers"], {"source": "acme/deployer"})

    assert response.status_code == 200, response.content
    draft = response.json()
    assert github.urls == ["https://codeload.github.com/acme/deployer/tar.gz/HEAD"]
    assert {
        key: draft[key]
        for key in ("name", "description", "category", "website_url", "repository_url")
    } == {
        "name": "deployer",
        "description": "Deploys apps.",
        "category": "development",
        "website_url": "https://acme.test",
        "repository_url": "https://github.com/acme/deployer",
    }
    assert [(s["name"], s["description"]) for s in draft["skills"]] == [
        ("review", "Review pull requests."),
        ("ship", "Ship it."),
    ]
    assert draft["skills"][0]["source_url"] == (
        f"https://github.com/acme/deployer/tree/{COMMIT}/skills/review"
    )
    assert draft["mcp_config"] == {
        "mcpServers": {
            "deploy": {
                "command": "npx",
                "args": ["-y", "@acme/deploy", "{{setting.region}}"],
                "env": {"TOKEN": "${API_TOKEN}"},
            }
        }
    }
    assert draft["settings"] == [
        {
            "key": "region",
            "label": "Region",
            "description": "",
            "type": "text",
            "required": True,
            "default": "",
            "options": [],
        }
    ]
    assert "base64 -d" in draft["setup_script_linux"]
    assert draft["notices"] == [
        "1 command(s) became skills; $ARGUMENTS stays plain text",
        "MCP server 'local' runs files of the plugin itself and was left out",
        "bin/ became a setup script installing its programs into ~/.local/bin",
        "Hooks are not imported: OpenCuria's permission gates decide what runs",
    ]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        pytest.param(
            {"README.md": b"# Nothing"},
            "No Claude Code plugin (.claude-plugin/plugin.json) found",
            id="no-plugin",
        ),
        pytest.param(
            {".claude-plugin/plugin.json": _manifest()},
            "The plugin has no skills, commands or MCP servers",
            id="empty-plugin",
        ),
        pytest.param(
            {".claude-plugin/plugin.json": b"{not json"},
            "plugin.json is not valid JSON",
            id="broken-manifest",
        ),
        pytest.param(
            {
                ".claude-plugin/marketplace.json": json.dumps(
                    {
                        "plugins": [
                            {"name": "one", "source": "./one"},
                            {"name": "two", "source": "./two"},
                        ]
                    }
                ).encode()
            },
            "a marketplace with several plugins",
            id="ambiguous-marketplace",
        ),
    ],
)
def test_unusable_claude_code_plugins_answer_import_failed(
    client: Client, github: GitHub, files: dict[str, bytes], message: str
):
    github.files = files
    ctx = api_context()

    response = post_json(client, PLUGIN, ctx["headers"], {"source": "acme/deployer"})

    assert response.status_code == 400
    assert response.json()["code"] == "import_failed"
    assert message in response.json()["detail"]


# -- Access --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "body"),
    [
        pytest.param(SKILLS, {"source": "acme/skills"}, id="skills"),
        pytest.param(ZIP, {"content_base64": zipped({"SKILL.md": NOTES})}, id="zip"),
        pytest.param(PLUGIN, {"source": "acme/deployer"}, id="plugin"),
    ],
)
def test_imports_need_a_caller_with_the_plugin_write_scope(
    client: Client, github: GitHub, path: str, body: dict[str, str]
):
    reader = api_context(permissions=[APIKeyPermission.PLUGINS_READ.value])

    refused = post_json(client, path, reader["headers"], body)
    anonymous = client.post(path, data=body, content_type="application/json")

    assert refused.status_code == 403
    assert refused.json()["code"] == "permission_denied"
    assert anonymous.status_code == 401
    assert github.urls == []
