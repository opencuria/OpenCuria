"""The orientation tools: context and model catalog."""

from __future__ import annotations

import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.harness.engines.service import EngineCatalogService
from apps.harness.models.sessions import HarnessSession
from apps.harness.providers.base import ProviderError
from apps.harness.providers.models_catalog import ProviderModel
from apps.mcp_app.tools import context as context_tools
from apps.runners.models.workspaces import Workspace
from common.exceptions import AuthenticationError, NotFoundError
from common.workspace_sharing import WorkspaceSharing
from tests.apps.mcp_app.conftest import fails, ok, tools_of
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)

served = tools_of(context_tools)


async def test_context_reports_workspace_scope_and_counts(world):
    data = await ok(world.ctx(), "opencuria_context")

    assert data["organization"]["name"] == world.org.name
    assert data["organization"]["role"] == "member"
    assert data["current_workspace_id"] == str(world.workspace.id)
    assert data["counts"] == {
        "workspaces": 1,
        "workspaces_running": 1,
        "chats": 0,
        "chats_running": 0,
        "chats_waiting_for_input": 0,
        "scheduled_tasks": 0,
        "skills": 0,
    }
    assert {engine["engine"] for engine in data["engines"]} == {
        "native",
        "claude",
        "codex",
    }


def _shared_chat(world, sharing: WorkspaceSharing) -> User:
    """Share the world's workspace that has one busy chat; return a member."""
    HarnessSession.objects.create(
        workspace=world.workspace,
        organization_id=world.org.id,
        created_by=world.user,
        status="busy",
    )
    Workspace.objects.filter(id=world.workspace.id).update(sharing=sharing)
    return create_member(world.org)


@pytest.mark.parametrize(
    ("sharing", "chats"), [(WorkspaceSharing.PREVIEWS, 0), (WorkspaceSharing.USE, 1)]
)
async def test_context_counts_shared_workspaces_and_chats_members_may_use(
    world, sharing, chats
):
    member = await sync_to_async(_shared_chat)(world, sharing)

    counts = (await ok(world.ctx(user=member), "opencuria_context"))["counts"]

    assert (counts["workspaces"], counts["workspaces_running"]) == (1, 1)
    assert (counts["chats"], counts["chats_running"]) == (chats, chats)


async def test_context_shows_a_connected_engine_with_its_default_model(
    world, codex_account
):
    data = await ok(world.ctx(), "opencuria_context")

    engines = {engine["engine"]: engine for engine in data["engines"]}
    assert engines["codex"]["connected"] is True
    assert engines["claude"]["connected"] is False
    assert engines["native"]["default_model"] == "organization default"


CATALOG = [
    ProviderModel(
        id="anthropic/claude-sonnet-9",
        name="Claude Sonnet 9",
        reasoning_efforts=("low", "high"),
        default_effort="high",
        supports_tools=True,
        context_length=200_000,
        provider="anthropic",
    ),
    ProviderModel(
        id="openai/gpt-6",
        name="GPT-6",
        reasoning_efforts=(),
        default_effort="",
        supports_tools=True,
        provider="openai",
    ),
    ProviderModel(
        id="meta/llama-5",
        name="",
        reasoning_efforts=(),
        default_effort="",
        supports_tools=True,
        provider="OpenRouter",
    ),
]


@pytest.fixture
def catalog(monkeypatch) -> list[tuple[str, uuid.UUID, int]]:
    """Serve CATALOG for every engine and record the catalog lookups."""
    lookups: list[tuple[str, uuid.UUID, int]] = []

    def list_models(self, engine, organization_id, user_id, **_scope):
        lookups.append((engine, organization_id, user_id))
        return CATALOG

    monkeypatch.setattr(EngineCatalogService, "list_models", list_models)
    return lookups


async def test_model_list_maps_the_native_catalog_of_the_caller(world, catalog):
    data = await ok(world.ctx(), "model_list")

    assert catalog == [("native", world.org.id, world.user.id)]
    assert data["engine"] == "native"
    assert data["models"] == [
        {
            "model": "anthropic/claude-sonnet-9",
            "name": "Claude Sonnet 9",
            "provider": "anthropic",
            "reasoning_efforts": ["low", "high"],
            "default_effort": "high",
            "context_length": 200_000,
        },
        {"model": "openai/gpt-6", "name": "GPT-6", "provider": "openai"},
        {"model": "meta/llama-5", "provider": "OpenRouter"},
    ]
    assert data["total"] == 3
    assert data["has_more"] is False


@pytest.mark.parametrize(
    ("query", "models"),
    [
        ("  SONNET ", ["anthropic/claude-sonnet-9"]),
        ("gpt-6", ["openai/gpt-6"]),
        ("sonnet 9", ["anthropic/claude-sonnet-9"]),
        ("openrouter", ["meta/llama-5"]),
        ("o", ["anthropic/claude-sonnet-9", "openai/gpt-6", "meta/llama-5"]),
        ("mistral", []),
    ],
)
async def test_model_list_filters_on_id_name_and_provider(
    world, catalog, query, models
):
    data = await ok(world.ctx(), "model_list", engine="claude", query=query)

    assert data["engine"] == "claude"
    assert [row["model"] for row in data["models"]] == models
    assert catalog[0][0] == "claude"


async def test_model_list_pages_the_catalog(world, catalog):
    first = await ok(world.ctx(), "model_list", limit=2)
    rest = await ok(world.ctx(), "model_list", limit=2, offset=first["next_offset"])

    assert [row["model"] for row in first["models"]] == [
        "anthropic/claude-sonnet-9",
        "openai/gpt-6",
    ]
    assert (first["has_more"], first["next_offset"]) == (True, 2)
    assert [row["model"] for row in rest["models"]] == ["meta/llama-5"]
    assert rest["has_more"] is False


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ProviderError("upstream 502 with secret details"), "temporarily unavailable"),
        (NotFoundError("HarnessEngine", "codex"), "'codex' engine is not connected"),
        (AuthenticationError("expired"), "'codex' engine is not connected"),
    ],
)
async def test_model_list_explains_an_unavailable_catalog(
    world, monkeypatch, error, message
):
    def list_models(self, engine, organization_id, user_id, **_scope):
        raise error

    monkeypatch.setattr(EngineCatalogService, "list_models", list_models)

    text = await fails(world.ctx(), "model_list", engine="codex")

    assert message in text
    assert "secret details" not in text


async def test_model_list_refuses_an_unknown_engine(world, catalog):
    text = await fails(world.ctx(), "model_list", engine="gemini")

    assert "engine" in text
    assert catalog == []
