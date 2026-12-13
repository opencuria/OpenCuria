"""Harness session timeline REST contracts: projection, windows, gates and encoding."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import NewSession
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.services import HarnessService
from tests.apps.harness.support.helpers import api_client
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(conversations_api, sessions_api)

READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]


def test_timeline_todos_abort_flow(api_setup, fake_harness_service):
    """Timeline, todos and abort endpoints honor read/run permissions."""
    run_client = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=RUN
    )
    created = run_client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "flow"}),
        content_type="application/json",
    )
    assert created.status_code == 201
    session_id = created.json()["id"]

    read_client = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=READ
    )
    timeline = read_client.get(f"/api/v1/harness/sessions/{session_id}/timeline")
    assert timeline.status_code == 200
    assert "messages" in timeline.json()
    assert timeline.json()["permissions"] == []
    assert timeline.json()["questions"] == []
    removed = read_client.get(f"/api/v1/harness/sessions/{session_id}/parts")
    assert removed.status_code == 404

    todos = read_client.get(f"/api/v1/harness/sessions/{session_id}/todos")
    assert todos.status_code == 200
    assert todos.json() == []

    denied = read_client.post(f"/api/v1/harness/sessions/{session_id}/abort")
    assert denied.status_code == 403

    stranger_client = api_client(
        user=api_setup["stranger"], org=api_setup["org"], permissions=RUN
    )
    foreign = stranger_client.post(f"/api/v1/harness/sessions/{session_id}/abort")
    assert foreign.status_code == 404

    abort = run_client.post(f"/api/v1/harness/sessions/{session_id}/abort")
    assert abort.status_code == 200


@dataclass(frozen=True)
class _ProjectedParts:
    """A session whose assistant answer has text, tool and patch parts."""

    session: HarnessSession
    assistant: HarnessMessage
    text_part: HarnessPart
    tool: HarnessPart
    patch: HarnessPart


def _seed_projected_parts(
    service: HarnessService, api_setup: dict[str, Any], harness_id: str
) -> _ProjectedParts:
    session = service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="timeline",
        ),
    )
    session.harness_id = harness_id
    session.save(update_fields=["harness_id"])
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="answer", harness_id=harness_id
    )
    text_part = HarnessPartRepository.create(
        message_id=assistant.id,
        type="text",
        state="completed",
        output="answer",
    )
    tool = HarnessPartRepository.create(
        message_id=assistant.id,
        type="tool",
        state="completed",
        call_id="call-1",
        title="Read a.txt",
        input={"tool": "read", "arguments": '{"path":"a.txt"}'},
        output="large tool output",
        meta={"step": 2, "attachments": [{"url": "data:image/png;base64,SECRET"}]},
    )
    patch = HarnessPartRepository.create(
        message_id=assistant.id,
        type="patch",
        state="completed",
        title="Patch src/a.py",
        output="--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-old\n+new",
        meta={"path": "src/a.py", "old_content": "old copy", "new_content": "new copy"},
    )
    patch.display["_reasoning_line"] = "internal incremental state"
    patch.save(update_fields=["display"])
    return _ProjectedParts(session, assistant, text_part, tool, patch)


def _timeline(client: Client, session_id: uuid.UUID) -> dict[str, Any]:
    response = client.get(f"/api/v1/harness/sessions/{session_id}/timeline")
    assert response.status_code == 200
    return response.json()


def _by_id(items: list[dict[str, Any]], item_id: uuid.UUID) -> dict[str, Any]:
    return next(item for item in items if item["id"] == str(item_id))


def _assert_compact_parts(parts: list[dict[str, Any]], seed: _ProjectedParts) -> None:
    """Tool and patch parts arrive without their detail fields."""
    tool_view = _by_id(parts, seed.tool.id)
    assert tool_view["detail_loaded"] is False
    assert tool_view["tool"] == "read"
    assert tool_view["input"] == {"tool": "read"}
    assert tool_view["output"] == ""
    assert tool_view["meta"] == {}
    patch_view = _by_id(parts, seed.patch.id)
    assert len(patch_view["display"]["preview"]) <= 4
    assert patch_view["display"]["additions"] == 1
    assert patch_view["display"]["deletions"] == 1
    assert "_reasoning_line" not in patch_view["display"]


def _assert_empty_assistant_hides_content(
    client: Client, seed: _ProjectedParts, harness_id: str
) -> None:
    empty_assistant = HarnessMessageRepository.create(
        session_id=seed.session.id,
        role="assistant",
        content="aggregate assistant content must not leak",
        harness_id=harness_id,
    )
    messages = _timeline(client, seed.session.id)["messages"]
    empty_view = _by_id(messages, empty_assistant.id)
    assert empty_view["content"] == ""
    assert empty_view["parts"] == []


def _assert_question_preview(client: Client, seed: _ProjectedParts) -> None:
    """Newly persisted questions retain their compact question/answer preview."""
    question_part = HarnessPartRepository.create(
        message_id=seed.assistant.id,
        type="tool",
        state="completed",
        title="Which color?",
        input={
            "tool": "question",
            "arguments": '{"questions":[{"question":"Which color?"}]}',
        },
        output='{"answers":["blue"]}',
    )
    HarnessPartRepository.mark_state(question_part, "completed")
    messages = _timeline(client, seed.session.id)["messages"]
    parts = [part for message in messages for part in message["parts"]]
    assert _by_id(parts, question_part.id)["display"]["question_rows"] == [
        {
            "header": "",
            "question": "Which color?",
            "options": [],
            "multiple": False,
            "answer": "blue",
        }
    ]


def _assert_part_details(client: Client, seed: _ProjectedParts) -> None:
    """Explicit expansion loads one part with its detail fields."""
    base = f"/api/v1/harness/sessions/{seed.session.id}/parts"
    detail = client.get(f"{base}/{seed.tool.id}")
    assert detail.status_code == 200
    assert detail.json()["detail_loaded"] is True
    assert detail.json()["input"] == {"tool": "read", "arguments": '{"path":"a.txt"}'}
    assert detail.json()["output"] == "large tool output"
    assert "attachments" in detail.json()["meta"]
    patch_detail = client.get(f"{base}/{seed.patch.id}").json()
    assert "_reasoning_line" not in patch_detail["display"]
    assert patch_detail["output"].startswith("--- a/src/a.py")
    assert not {"old_content", "new_content"} & patch_detail["meta"].keys()


@pytest.mark.parametrize("harness_id", ["native", "claude", "codex"])
def test_timeline_projects_parts_and_detail_endpoint_is_session_scoped(
    api_setup, fake_harness_service, harness_id
):
    """Timeline omits detail fields; explicit expansion loads one owned part."""
    seed = _seed_projected_parts(fake_harness_service, api_setup, harness_id)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    envelope = _timeline(client, seed.session.id)
    assert envelope["session"]["harness_id"] == harness_id
    assert {message["harness_id"] for message in envelope["messages"]} == {harness_id}
    assert {"session", "messages", "permissions", "questions"} <= envelope.keys()
    assistant_view = _by_id(envelope["messages"], seed.assistant.id)
    # Timeline clients reconstruct assistant text exclusively from ordered parts.
    assert assistant_view["content"] == ""
    assert _by_id(assistant_view["parts"], seed.text_part.id)["output"] == "answer"
    _assert_empty_assistant_hides_content(client, seed, harness_id)
    _assert_compact_parts(assistant_view["parts"], seed)
    _assert_question_preview(client, seed)
    _assert_part_details(client, seed)
    other = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="other session",
        ),
    )
    detail = client.get(f"/api/v1/harness/sessions/{other.id}/parts/{seed.tool.id}")
    assert detail.status_code == 404


def test_timeline_includes_descendant_pending_gates(api_setup, fake_harness_service):
    """GET timeline includes child gates, not sibling-tree gates."""
    parent = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="parent",
        ),
    )
    child = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="explore",
            agent_name="explore",
            parent_id=parent.id,
            title="Explore backend",
        ),
    )
    other_parent = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="other",
        ),
    )
    other_child = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="other child",
            agent_name="explore",
            parent_id=other_parent.id,
        ),
    )
    child_perm = PermissionRequestRepository.create(
        organization_id=api_setup["org"].id,
        session_id=child.id,
        workspace_id=api_setup["owned"].id,
        tool="bash",
        pattern="find /workspace",
        title="$ find /workspace",
    )
    PermissionRequestRepository.create(
        organization_id=api_setup["org"].id,
        session_id=other_child.id,
        workspace_id=api_setup["owned"].id,
        tool="bash",
        pattern="rm -rf /tmp",
        title="$ rm -rf /tmp",
    )
    child_question = QuestionRequestRepository.create(
        organization_id=api_setup["org"].id,
        session_id=child.id,
        workspace_id=api_setup["owned"].id,
        questions=[{"question": "Which file?"}],
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    parent_body = client.get(f"/api/v1/harness/sessions/{parent.id}/timeline").json()
    assert [item["request_id"] for item in parent_body["permissions"]] == [
        str(child_perm.id)
    ]
    assert parent_body["permissions"][0]["session_id"] == str(child.id)
    assert parent_body["permissions"][0]["agent_name"] == "explore"
    assert [item["request_id"] for item in parent_body["questions"]] == [
        str(child_question.id)
    ]
    assert parent_body["questions"][0]["agent_name"] == "explore"

    child_body = client.get(f"/api/v1/harness/sessions/{child.id}/timeline").json()
    assert [item["request_id"] for item in child_body["permissions"]] == [
        str(child_perm.id)
    ]
    other_body = client.get(
        f"/api/v1/harness/sessions/{other_parent.id}/timeline"
    ).json()
    assert [item["session_id"] for item in other_body["permissions"]] == [
        str(other_child.id)
    ]


def _chat_with_turns(api_setup, service, turns: int):
    """A session of *turns* user/assistant pairs at positions 0..2*turns-1."""
    session = service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="seed",
        ),
    )
    HarnessMessage.objects.filter(session_id=session.id).delete()
    for turn in range(turns):
        HarnessMessageRepository.create(
            session_id=session.id,
            role="user",
            content=f"prompt {turn}",
        )
        assistant = HarnessMessageRepository.create(
            session_id=session.id, role="assistant"
        )
        HarnessPartRepository.create(
            message_id=assistant.id,
            type="text",
            state="completed",
            output=f"answer {turn}",
        )
    return session


def test_timeline_window_returns_newest_messages_and_older_flag(
    api_setup, fake_harness_service
):
    """limit keeps the newest rows with their own parts; before pages back.

    ``older_count`` is how many messages precede the returned ones."""
    session = _chat_with_turns(api_setup, fake_harness_service, 5)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    url = f"/api/v1/harness/sessions/{session.id}/timeline"

    everything = client.get(url).json()
    assert len(everything["messages"]) == 10
    assert everything["older_count"] == 0

    tail = client.get(url, {"limit": 4}).json()
    assert [m["position"] for m in tail["messages"]] == [6, 7, 8, 9]
    assert tail["older_count"] == 6
    assert [p["output"] for m in tail["messages"] for p in m["parts"]] == [
        "answer 3",
        "answer 4",
    ]
    assert tail["session"]["id"] == str(session.id)
    assert tail["todos"] == []

    page = client.get(url, {"limit": 4, "before": 6}).json()
    assert [m["position"] for m in page["messages"]] == [2, 3, 4, 5]
    assert page["older_count"] == 2

    first = client.get(url, {"limit": 4, "before": 2}).json()
    assert [m["position"] for m in first["messages"]] == [0, 1]
    assert first["older_count"] == 0

    # Everything from a known message on, however much arrived since.
    delta = client.get(url, {"since": 7}).json()
    assert [m["position"] for m in delta["messages"]] == [7, 8, 9]
    assert delta["older_count"] == 7
    assert [p["output"] for m in delta["messages"] for p in m["parts"]] == [
        "answer 3",
        "answer 4",
    ]

    beyond = client.get(url, {"since": 50}).json()
    assert beyond["messages"] == []
    assert beyond["older_count"] == 10


def test_timeline_window_keeps_ownership_scope(api_setup, fake_harness_service):
    """A window never widens access: foreign sessions stay 404."""
    session = _chat_with_turns(api_setup, fake_harness_service, 1)
    stranger = api_client(
        user=api_setup["stranger"], org=api_setup["org"], permissions=READ
    )
    response = stranger.get(
        f"/api/v1/harness/sessions/{session.id}/timeline", {"limit": 1}
    )
    assert response.status_code == 404


def test_timeline_is_gzipped_for_clients_that_accept_it(
    api_setup, fake_harness_service
):
    """A long transcript travels compressed and decodes to the plain payload."""
    import gzip

    session = _chat_with_turns(api_setup, fake_harness_service, 30)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    url = f"/api/v1/harness/sessions/{session.id}/timeline"
    plain = client.get(url)
    packed = client.get(url, HTTP_ACCEPT_ENCODING="gzip")
    assert not plain.has_header("Content-Encoding")
    assert packed["Content-Encoding"] == "gzip"
    assert len(packed.content) < len(plain.content)
    assert json.loads(gzip.decompress(packed.content)) == plain.json()
