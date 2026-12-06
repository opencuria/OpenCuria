"""Plugin skills: SKILL.md parsing/rendering, stable skill IDs and the selection
of usable skills.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole, Organization
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginSkill,
)
from apps.plugins.schemas import PluginPayload
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginEditor,
    PluginService,
)
from apps.plugins.services.skills import PluginSkillService
from apps.plugins.services.validation import normalize_skill_payload
from tests.apps.plugins.personal_fixtures import create_plugin, make_caller, make_org

# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


def test_normalize_skill_payload_uses_and_strips_frontmatter():
    document = "---\nname: Deploy\ndescription: Ships the app.\n---\n\nRun deploy."
    normalized = normalize_skill_payload({"body": document}, 0)
    assert normalized["name"] == "Deploy"
    assert normalized["slug"] == "deploy"
    assert normalized["description"] == "Ships the app."
    assert normalized["body"] == "Run deploy."

    explicit = normalize_skill_payload(
        {"name": "Ship", "description": "Mine.", "body": document}, 3
    )
    assert (explicit["name"], explicit["description"], explicit["position"]) == (
        "Ship",
        "Mine.",
        3,
    )
    derived = normalize_skill_payload(
        {"name": "Docs", "body": "```\n# Heading\n\nProse  line.\n"}, 0
    )
    assert derived["description"] == "Heading"

    for item, message in (
        ({"name": "Long", "description": "x" * 1025, "body": "b"}, "1024"),
        ({"name": "Empty", "body": "---\nname: x\n---\n"}, "must not be empty"),
        ({"body": "No name anywhere."}, "Skill name must not be empty"),
        ({"name": "Typed", "description": 5, "body": "b"}, "must be text"),
    ):
        with pytest.raises(ValueError, match=message):
            normalize_skill_payload(item, 0)


@pytest.mark.django_db
def test_skill_ids_survive_renames_and_reorders():
    org = make_org()
    owner = make_caller(org)
    plugin = create_plugin(
        owner.user,
        org,
        skills=[{"name": "Alpha", "body": "A."}, {"name": "Beta", "body": "B."}],
    )
    alpha, beta = plugin["skills"]
    service = PluginService()

    updated = service.update_plugin(
        plugin["id"],
        PluginEditor(org.id, owner.user),
        PluginChanges(),
        PluginComponents(
            skills=[
                {"id": str(beta["id"]), "name": "Bee", "body": "B2."},
                {"name": "Alpha", "body": "A2."},
            ]
        ),
    )
    assert [(s["id"], s["name"], s["position"]) for s in updated["skills"]] == [
        (beta["id"], "Bee", 0),
        (alpha["id"], "Alpha", 1),
    ]

    other = create_plugin(
        owner.user, org, name="Other", skills=[{"name": "Gamma", "body": "G."}]
    )
    gamma_id = other["skills"][0]["id"]
    replaced = service.update_plugin(
        plugin["id"],
        PluginEditor(org.id, owner.user),
        PluginChanges(),
        PluginComponents(skills=[{"id": str(gamma_id), "name": "Delta", "body": "D."}]),
    )
    # IDs of another plugin's skills are never adopted.
    assert replaced["skills"][0]["id"] not in {alpha["id"], beta["id"], gamma_id}
    assert PluginSkill.objects.get(id=gamma_id).plugin_id == other["id"]
    assert not PluginSkill.objects.filter(id__in=[alpha["id"], beta["id"]]).exists()


def _released_builtin(org) -> None:
    builtin = Plugin.objects.create(name="Builtin", slug=f"b-{uuid.uuid4().hex[:6]}")
    PluginSkill.objects.create(plugin=builtin, name="Builtin", slug="builtin", body="B")
    OrgPluginActivation.objects.create(organization=org, plugin=builtin)


def _released_elsewhere(plugin: PluginPayload) -> Organization:
    """Move an organization plugin to another organization that releases it."""
    foreign_org = make_org("Foreign")
    Plugin.objects.filter(id=plugin["id"]).update(organization=foreign_org)
    OrgPluginActivation.objects.create(organization=foreign_org, plugin_id=plugin["id"])
    return foreign_org


@pytest.mark.django_db
def test_plugin_skill_service_selects_usable_skills():
    org = make_org()
    member = make_caller(org)
    admin = make_caller(org, role=MembershipRole.ADMIN)
    mine = create_plugin(
        member.user,
        org,
        name="Mine",
        skills=[{"name": "Mine", "description": "Personal.", "body": "Mine body."}],
    )

    def shared(name: str, *, released: bool, **fields: Any) -> PluginPayload:
        plugin = create_plugin(
            admin.user,
            org,
            name=name,
            scope="organization",
            admin=True,
            skills=[{"name": name, "body": f"{name} body."}],
            **fields,
        )
        if released:
            OrgPluginActivation.objects.create(organization=org, plugin_id=plugin["id"])
        return plugin

    team = shared("Team", released=True)
    draft = shared("Draft", released=False)
    shared("Disabled", released=True, enabled=False)
    create_plugin(
        make_caller(org).user,
        org,
        name="Theirs",
        skills=[{"name": "Theirs", "body": "T"}],
    )
    _released_builtin(org)
    foreign_org = _released_elsewhere(shared("Foreign", released=False))
    created = {"Mine", "Team", "Draft", "Disabled", "Theirs", "Builtin", "Foreign"}
    service = PluginSkillService()

    usable = [
        skill
        for skill in service.list_usable(user_id=member.user.id, organization_id=org.id)
        if skill.name in created
    ]
    assert sorted((s.name, s.plugin.scope) for s in usable) == [
        ("Builtin", "builtin"),
        ("Mine", "personal"),
        ("Team", "organization"),
    ]
    mine_id, team_id = str(mine["skills"][0]["id"]), str(team["skills"][0]["id"])
    draft_id = str(draft["skills"][0]["id"])

    bodies = service.resolve_bodies(
        [team_id, mine_id], user_id=member.user.id, organization_id=org.id
    )
    assert bodies == [
        '---\nname: team\ndescription: "Team body."\n---\n\nTeam body.\n',
        '---\nname: mine\ndescription: "Personal."\n---\n\nMine body.\n',
    ]
    with pytest.raises(ValueError, match="not found or not accessible"):
        service.resolve_bodies(
            [draft_id], user_id=member.user.id, organization_id=org.id
        )
    with pytest.raises(ValueError, match="Invalid skill_id"):
        service.resolve_bodies(["junk"], user_id=member.user.id, organization_id=org.id)
    assert service.filter_available_ids(
        [mine_id, draft_id, "junk", mine_id, team_id],
        user_id=member.user.id,
        organization_id=org.id,
    ) == [mine_id, team_id]

    # Personal skills follow their owner; shared ones stay in their org.
    elsewhere = service.list_usable(
        user_id=member.user.id, organization_id=foreign_org.id
    )
    assert {s.name for s in elsewhere} & created == {"Mine", "Foreign"}


@pytest.mark.django_db
def test_skills_endpoint_lists_usable_plugin_skills(client: Client):
    org = make_org()
    member = make_caller(org)
    admin = make_caller(org, role=MembershipRole.ADMIN)
    mine = create_plugin(
        member.user,
        org,
        name="Mine",
        skills=[{"name": "Mine", "description": "Personal.", "body": "Body."}],
    )
    team = create_plugin(
        admin.user,
        org,
        name="Team",
        scope="organization",
        admin=True,
        skills=[{"name": "Team", "body": "Team body."}],
    )
    create_plugin(
        admin.user,
        org,
        name="Draft",
        scope="organization",
        admin=True,
        skills=[{"name": "Draft", "body": "Draft body."}],
    )
    OrgPluginActivation.objects.create(organization=org, plugin_id=team["id"])

    response = member.get(client, "/api/v1/skills/")

    assert response.status_code == 200
    rows = {row["name"]: row for row in response.json()}
    assert "Draft" not in rows
    assert rows["Mine"] == {
        "id": str(mine["skills"][0]["id"]),
        "name": "Mine",
        "description": "Personal.",
        "plugin_id": str(mine["id"]),
        "plugin_name": "Mine",
        "scope": "personal",
    }
    assert (rows["Team"]["scope"], rows["Team"]["plugin_name"]) == (
        "organization",
        "Team",
    )
    created = member.post(client, "/api/v1/skills/", {"name": "X", "body": "Y"})
    assert created.status_code == 405
    no_permission = make_caller(org, permissions=[APIKeyPermission.PLUGINS_READ.value])
    denied = no_permission.get(client, "/api/v1/skills/")
    assert denied.status_code == 403
    assert denied.json()["code"] == "permission_denied"
    assert "skills:write" not in {permission.value for permission in APIKeyPermission}
