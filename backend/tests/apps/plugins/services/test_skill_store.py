"""Skill files are stored by content hash on upload and import, read back by owner.

Uploads are base64 with a size limit, stored once per hash; imports (ZIP,
Git, Claude Code plugins) store their files right away and return editor
drafts that name them by hash. Reading a file goes through the plugin's
visibility, so other users never reach it.
"""

from __future__ import annotations

import base64
import hashlib
import io
import uuid
import zipfile

import pytest

from apps.organizations.models import MembershipRole
from apps.plugins.models import SkillBlob
from apps.plugins.services import skill_store
from apps.plugins.services.plugin_imports import PluginImport
from apps.plugins.services.plugins import (
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
)
from apps.plugins.services.setting_values import SettingFields
from apps.plugins.services.skill_folders import FolderFile
from apps.plugins.services.skill_imports import (
    ImportedSkill,
    ImportResult,
    SkillImportError,
)
from apps.plugins.services.skill_store import SkillStoreService, decode_base64
from common.exceptions import NotFoundError
from tests.apps.plugins.personal_fixtures import Caller, make_caller, make_org

pytestmark = pytest.mark.django_db


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _zip(entries: dict[str, tuple[bytes, int]]) -> bytes:
    """Return a ZIP archive of (bytes, unix mode) entries."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (data, mode) in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            archive.writestr(info, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        (_b64(b"hello"), 5, b"hello"),
        ("not base64!", 100, "not base64 encoded"),
        (_b64(b"x" * 11), 10, "too large"),
        ("A" * 100, 10, "too large"),
    ],
)
def test_decode_base64_checks_encoding_and_size(
    text: str, limit: int, expected: bytes | str
) -> None:
    if isinstance(expected, bytes):
        assert decode_base64(text, limit=limit) == expected
        return
    with pytest.raises(SkillImportError, match=expected):
        decode_base64(text, limit=limit)


def test_upload_stores_each_content_once() -> None:
    service = SkillStoreService()
    data = b"#!/bin/sh\necho once\n"

    first = service.upload(_b64(data))
    second = service.upload(_b64(data))

    assert (
        first
        == second
        == {
            "path": "",
            "sha256": _sha(data),
            "size": len(data),
            "executable": False,
        }
    )
    assert SkillBlob.objects.filter(sha256=_sha(data)).count() == 1
    assert bytes(SkillBlob.objects.get(sha256=_sha(data)).data) == data


def test_upload_refuses_files_over_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(skill_store, "MAX_SKILL_FILE_BYTES", 4)

    with pytest.raises(SkillImportError, match="too large"):
        SkillStoreService().upload(_b64(b"12345"))
    assert not SkillBlob.objects.filter(sha256=_sha(b"12345")).exists()


def test_import_zip_stores_files_and_returns_drafts() -> None:
    script, notes = b"#!/bin/sh\nexit 0\n", b"# Notes\n"
    archive = _zip(
        {
            "deploy/SKILL.md": (
                b"---\nname: deploy\ndescription: Ship it\nlicense: MIT\n---\nSteps",
                0o100644,
            ),
            "deploy/scripts/run.sh": (script, 0o100755),
            "deploy/notes.md": (notes, 0o100644),
        }
    )

    drafts, notices = SkillStoreService().import_zip(_b64(archive))

    assert notices == []
    assert drafts == [
        {
            "name": "deploy",
            "description": "Ship it",
            "body": "Steps",
            "license": "MIT",
            "compatibility": "",
            "metadata": {},
            "allowed_tools": "",
            "source_url": "",
            "files": [
                {
                    "path": "notes.md",
                    "sha256": _sha(notes),
                    "size": len(notes),
                    "executable": False,
                },
                {
                    "path": "scripts/run.sh",
                    "sha256": _sha(script),
                    "size": len(script),
                    "executable": True,
                },
            ],
        }
    ]
    assert SkillBlob.objects.filter(sha256__in=[_sha(script), _sha(notes)]).count() == 2


def test_import_zip_refuses_other_files() -> None:
    with pytest.raises(SkillImportError, match="not a ZIP archive"):
        SkillStoreService().import_zip(_b64(b"plain text"))


def test_imports_from_github_return_drafts_and_plugin_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skill = ImportedSkill(
        name="lint",
        description="Lint code",
        body="Run the linter.",
        metadata={"author": "Acme"},
        source_url="https://github.com/acme/skills/tree/abc/lint",
        files=(FolderFile("bin/lint", b"#!/bin/sh\n", executable=True),),
    )
    setting = SettingFields(
        key="region",
        label="Region",
        description="",
        type="select",
        required=True,
        default="eu",
        options=["eu", "us"],
        position=3,
    )
    monkeypatch.setattr(
        skill_store,
        "import_from_git",
        lambda source: ImportResult(skills=[skill], notices=[f"read {source}"]),
    )
    monkeypatch.setattr(
        skill_store,
        "import_claude_plugin",
        lambda source: PluginImport(
            name=source,
            category="development",
            skills=[skill],
            mcp_config={"mcpServers": {}},
            settings=[setting],
            setup_script_linux="npm i -g lint\n",
            notices=["kept"],
        ),
    )
    service = SkillStoreService()

    drafts, notices = service.import_git("acme/skills")
    plugin = service.import_plugin("acme/plugin")

    assert notices == ["read acme/skills"]
    assert drafts[0]["files"] == [
        {
            "path": "bin/lint",
            "sha256": _sha(b"#!/bin/sh\n"),
            "size": 10,
            "executable": True,
        }
    ]
    assert drafts[0]["metadata"] == {"author": "Acme"}
    assert SkillBlob.objects.filter(sha256=_sha(b"#!/bin/sh\n")).exists()
    assert plugin["skills"] == drafts
    assert plugin["settings"] == [
        {
            "key": "region",
            "label": "Region",
            "description": "",
            "type": "select",
            "required": True,
            "default": "eu",
            "options": ["eu", "us"],
        }
    ]
    assert (plugin["name"], plugin["category"], plugin["notices"]) == (
        "acme/plugin",
        "development",
        ["kept"],
    )
    assert plugin["setup_script_linux"] == "npm i -g lint\n"


@pytest.fixture
def owner() -> Caller:
    return make_caller(make_org())


def _plugin_with_file(owner: Caller, data: bytes) -> tuple[uuid.UUID, uuid.UUID]:
    sha = SkillStoreService().upload(_b64(data))["sha256"]
    created = PluginService().create_plugin(
        PluginEditor(owner.org.id, owner.user),
        PluginDraft(name="Docs"),
        PluginComponents(
            skills=[
                {
                    "name": "Guide",
                    "body": "Read it.",
                    "files": [{"path": "ref/api.md", "sha256": sha}],
                }
            ]
        ),
    )
    return created["id"], created["skills"][0]["id"]


def test_owner_reads_a_stored_file(owner: Caller) -> None:
    plugin_id, skill_id = _plugin_with_file(owner, b"# API v2\n")

    data = SkillStoreService.read_file(
        PluginEditor(owner.org.id, owner.user), plugin_id, skill_id, "./ref//api.md"
    )

    assert data == b"# API v2\n"


@pytest.mark.parametrize(
    ("reader", "skill", "path"),
    [
        ("member", "own", "ref/api.md"),
        ("admin", "own", "ref/api.md"),
        ("owner", "other", "ref/api.md"),
        ("owner", "own", "../ref/api.md"),
        ("owner", "own", "ref/missing.md"),
    ],
)
def test_reading_files_out_of_reach_is_not_found(
    owner: Caller, reader: str, skill: str, path: str
) -> None:
    plugin_id, skill_id = _plugin_with_file(owner, b"secret notes")
    if reader == "owner":
        editor = PluginEditor(owner.org.id, owner.user)
    else:
        role = MembershipRole.ADMIN if reader == "admin" else MembershipRole.MEMBER
        other = make_caller(owner.org, role=role)
        editor = PluginEditor(owner.org.id, other.user, admin=reader == "admin")

    with pytest.raises(NotFoundError):
        SkillStoreService.read_file(
            editor, plugin_id, skill_id if skill == "own" else uuid.uuid4(), path
        )
