"""Skill files over REST: uploads stored by content hash, downloads of saved files.

An upload needs the plugin write scope and stores its bytes once per hash;
the editor then saves a plugin with that hash. A download returns one file of
a skill of a plugin the caller sees, as a sandboxed attachment, and answers
404 for anything the caller does not see or that does not exist.
"""

from __future__ import annotations

import base64
import hashlib
import uuid

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.plugins import api as plugins_api
from apps.plugins.models import SkillBlob
from apps.plugins.services.skill_folders import MAX_SKILL_FILE_BYTES
from tests.apps.plugins.api_fixtures import ApiContext, api_context, post_json
from tests.apps.runners.factories import api_headers, create_member
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(plugins_api)

FILES = "/api/v1/plugins/skills/files/"
PLUGINS = "/api/v1/plugins/"
SCRIPT = b"#!/bin/sh\necho ready\n"


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _upload(client: Client, ctx: ApiContext, data: bytes):
    return post_json(client, FILES, ctx["headers"], {"content_base64": _encoded(data)})


def _plugin_with_file(
    client: Client, ctx: ApiContext, *, scope: str = "personal"
) -> tuple[str, str]:
    """Save a plugin whose skill holds ``scripts/run.sh``; return plugin, skill."""
    sha = _upload(client, ctx, SCRIPT).json()["sha256"]
    created = post_json(
        client,
        PLUGINS,
        ctx["headers"],
        {
            "name": f"Runner {uuid.uuid4().hex[:6]}",
            "scope": scope,
            "skills": [
                {
                    "name": "Run",
                    "body": "# Run\n\nRun scripts/run.sh.",
                    "files": [
                        {"path": "scripts/run.sh", "sha256": sha, "executable": True}
                    ],
                }
            ],
        },
    )
    assert created.status_code == 201, created.content
    plugin = created.json()
    return plugin["id"], plugin["skills"][0]["id"]


def _file_url(plugin_id: str, skill_id: str, path: str) -> str:
    return f"{PLUGINS}{plugin_id}/skills/{skill_id}/file/?path={path}"


# -- Upload ----------------------------------------------------------------------


def test_upload_stores_the_bytes_once_by_their_hash(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    sha = hashlib.sha256(SCRIPT).hexdigest()

    first = _upload(client, ctx, SCRIPT)
    again = _upload(client, ctx, SCRIPT)

    assert first.status_code == 201, first.content
    assert first.json() == {"sha256": sha, "size": len(SCRIPT)}
    assert again.json() == first.json()
    assert bytes(SkillBlob.objects.get(sha256=sha).data) == SCRIPT


def test_an_empty_file_is_a_file(client: Client):
    ctx = api_context()

    response = _upload(client, ctx, b"")

    assert response.status_code == 201
    assert response.json() == {"sha256": hashlib.sha256(b"").hexdigest(), "size": 0}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        pytest.param("not base64!", "not base64 encoded", id="not-base64"),
        pytest.param(
            _encoded(b"x" * (MAX_SKILL_FILE_BYTES + 1)), "too large", id="oversized"
        ),
    ],
)
def test_unreadable_or_oversized_uploads_are_refused(
    client: Client, content: str, message: str
):
    ctx = api_context()
    before = SkillBlob.objects.count()

    response = post_json(client, FILES, ctx["headers"], {"content_base64": content})

    assert response.status_code == 400
    assert response.json()["code"] == "validation_error"
    assert message in response.json()["detail"]
    assert SkillBlob.objects.count() == before


def test_uploads_need_the_plugin_write_scope(client: Client):
    reader = api_context(permissions=[APIKeyPermission.PLUGINS_READ.value])

    refused = _upload(client, reader, SCRIPT)
    anonymous = client.post(
        FILES,
        data={"content_base64": _encoded(SCRIPT)},
        content_type="application/json",
    )

    assert refused.status_code == 403
    assert refused.json()["code"] == "permission_denied"
    assert anonymous.status_code == 401
    assert not SkillBlob.objects.filter(
        sha256=hashlib.sha256(SCRIPT).hexdigest()
    ).exists()


# -- Saved files -------------------------------------------------------------------


def test_a_saved_skill_lists_its_files_without_their_bytes(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, _ = _plugin_with_file(client, ctx)

    listed = client.get(PLUGINS, headers=ctx["headers"]).json()
    plugin = next(entry for entry in listed if entry["id"] == plugin_id)

    assert plugin["skills"][0]["files"] == [
        {
            "path": "scripts/run.sh",
            "sha256": hashlib.sha256(SCRIPT).hexdigest(),
            "size": len(SCRIPT),
            "executable": True,
        }
    ]


def test_a_plugin_cannot_name_a_file_that_was_never_uploaded(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)

    response = post_json(
        client,
        PLUGINS,
        ctx["headers"],
        {
            "name": "Ghost",
            "skills": [
                {
                    "name": "Ghost",
                    "body": "# Ghost",
                    "files": [{"path": "a.txt", "sha256": "0" * 64}],
                }
            ],
        },
    )

    assert response.status_code == 400
    assert "is not stored" in response.json()["detail"]


# -- Download --------------------------------------------------------------------


def test_the_owner_downloads_a_file_as_a_sandboxed_attachment(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, skill_id = _plugin_with_file(client, ctx)

    response = client.get(
        _file_url(plugin_id, skill_id, "./scripts//run.sh"), headers=ctx["headers"]
    )

    assert response.status_code == 200
    assert response.content == SCRIPT
    assert response["Content-Type"] == "application/octet-stream"
    assert response["Content-Disposition"] == "attachment"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("scripts/missing.sh", id="unknown-path"),
        pytest.param("../scripts/run.sh", id="parent-segment"),
        pytest.param("/scripts/run.sh", id="absolute"),
        pytest.param("SKILL.md", id="skill-body"),
    ],
)
def test_paths_that_name_no_stored_file_are_not_found(client: Client, path: str):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, skill_id = _plugin_with_file(client, ctx)

    response = client.get(_file_url(plugin_id, skill_id, path), headers=ctx["headers"])

    assert response.status_code == 404


def test_unknown_skills_and_plugins_are_not_found(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, skill_id = _plugin_with_file(client, ctx)
    other_plugin, _ = _plugin_with_file(client, ctx)

    urls = [
        _file_url(plugin_id, str(uuid.uuid4()), "scripts/run.sh"),
        _file_url(str(uuid.uuid4()), skill_id, "scripts/run.sh"),
        # A skill is only reachable through its own plugin.
        _file_url(other_plugin, skill_id, "scripts/run.sh"),
    ]

    for url in urls:
        assert client.get(url, headers=ctx["headers"]).status_code == 404, url


def test_files_of_plugins_others_own_are_not_found(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, skill_id = _plugin_with_file(client, ctx)
    url = _file_url(plugin_id, skill_id, "scripts/run.sh")
    # Another organization, and an admin of the owner's organization: a
    # personal plugin stays its owner's.
    stranger = api_context()["headers"]
    org_admin = api_headers(
        create_member(ctx["org"], role=MembershipRole.ADMIN), ctx["org"]
    )

    assert client.get(url, headers=stranger).status_code == 404
    assert client.get(url, headers=org_admin).status_code == 404


def test_members_read_files_of_released_organization_plugins_only(client: Client):
    admin = api_context()
    plugin_id, skill_id = _plugin_with_file(client, admin, scope="organization")
    member = api_headers(create_member(admin["org"]), admin["org"])
    url = _file_url(plugin_id, skill_id, "scripts/run.sh")

    unreleased = client.get(url, headers=member)
    activation = post_json(
        client, f"{PLUGINS}{plugin_id}/activation/", admin["headers"], {"active": True}
    )
    released = client.get(url, headers=member)

    assert unreleased.status_code == 404
    assert activation.status_code == 200, activation.content
    assert released.status_code == 200
    assert released.content == SCRIPT


def test_downloads_need_the_plugin_read_scope(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    plugin_id, skill_id = _plugin_with_file(client, ctx)
    url = _file_url(plugin_id, skill_id, "scripts/run.sh")
    writer = api_headers(ctx["user"], ctx["org"], [APIKeyPermission.PLUGINS_WRITE])

    refused = client.get(url, headers=writer)

    assert refused.status_code == 403
    assert refused.json()["code"] == "permission_denied"
    assert client.get(url).status_code == 401
