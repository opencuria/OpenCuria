"""Clients repeat a message whose answer they never got; the chat holds it once."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import DataError, OperationalError

from apps.accounts.models import APIKey
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.commands import SteeringSnapshotRepository
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.runs import steering
from tests.apps.harness.api.phone_fixtures import Phone
from tests.apps.harness.engines.claude.service_fixtures import personal_skill
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)


async def test_a_repeated_first_message_opens_one_chat(phone: Phone) -> None:
    message_id = uuid.uuid4()
    at_once = await asyncio.gather(*(phone.create(message_id) for _ in range(3)))
    assert [answer.status_code for answer in at_once] == [201] * 3
    chat = uuid.UUID(at_once[0].json()["id"])
    await phone.end_turn(chat)
    later = await phone.create(message_id)
    assert later.status_code == 201
    assert {answer.json()["id"] for answer in (*at_once, later)} == {str(chat)}
    assert await phone.prompts(chat) == ["hello"]
    assert await HarnessSession.objects.acount() == 1


async def test_the_id_of_one_member_never_finds_the_chat_of_another(
    phone: Phone, api_setup: dict[str, Any]
) -> None:
    message_id = uuid.uuid4()
    mine = await phone.create(message_id)
    await phone.end_turn(uuid.UUID(mine.json()["id"]))
    await APIKey.objects.aupdate(user=api_setup["stranger"])
    foreign = await phone.create(message_id)
    assert foreign.status_code == 404
    phone.workspace_id = api_setup["foreign"].id
    theirs = await phone.create(message_id)
    assert theirs.status_code == 201
    assert theirs.json()["id"] != mine.json()["id"]


async def test_a_deleted_chat_is_not_opened_again_by_a_late_repeat(
    phone: Phone,
) -> None:
    message_id = uuid.uuid4()
    created = await phone.create(message_id)
    chat = uuid.UUID(created.json()["id"])
    await phone.end_turn(chat)
    deleted = await phone.request("DELETE", f"harness/sessions/{chat}")
    assert deleted.status_code == 204
    assert (await phone.create(message_id)).status_code == 404
    assert not await HarnessSession.objects.aexists()


async def test_a_first_message_nobody_could_carry_out_works_when_repeated(
    phone: Phone,
) -> None:
    message_id = uuid.uuid4()
    await phone.worker.stop()
    refused = await phone.create(message_id)
    assert (refused.status_code, refused.json()["code"]) == (
        503,
        "execution_unavailable",
    )
    assert not await HarnessSession.objects.aexists()
    await phone.restart_worker()
    created = await phone.create(message_id)
    assert created.status_code == 201, created.content
    chat = uuid.UUID(created.json()["id"])
    await phone.end_turn(chat)
    assert await phone.prompts(chat) == ["hello"]


async def test_a_message_that_met_a_database_restart_works_when_repeated(
    phone: Phone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker's database call broke before the message was stored."""
    look_for_open_run = HarnessRunRepository.get_open_for_session
    failures = iter([OperationalError("server closed the connection unexpectedly")])

    def fail_once(session_id: uuid.UUID) -> HarnessRun | None:
        for failure in failures:
            raise failure
        return look_for_open_run(session_id)

    chat, message_id = await phone.chat(), uuid.uuid4()
    monkeypatch.setattr(
        HarnessRunRepository, "get_open_for_session", staticmethod(fail_once)
    )

    lost = await phone.send(chat, "message", message_id)
    # Without a code, like the answer of a gateway: clients repeat such a message.
    assert (lost.status_code, lost.json()) == (
        503,
        {"detail": "The database is not available. Try again."},
    )
    assert (await phone.send(chat, "message", message_id)).status_code == 202
    await phone.end_turn(chat)
    assert await phone.prompts(chat) == ["hello", "again"]


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_steer_that_met_a_database_restart_works_when_repeated(
    phone: Phone, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    """The worker's database call broke before the turn had the message."""
    resolve = steering.resolve_message_skills
    failures = [OperationalError("server closed the connection unexpectedly")]

    def fail_once(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return resolve(*args, **kwargs)

    chat, message_id = await phone.chat(), uuid.uuid4()
    await phone.send(chat, "message", uuid.uuid4(), prompt="work")
    monkeypatch.setattr(steering, "resolve_message_skills", fail_once)
    assert (await phone.send(chat, "steer", message_id)).status_code == 503
    if stopped:
        abort = await phone.post(f"harness/sessions/{chat}/abort")
        assert abort.status_code == 200
        repeated = [await phone.send(chat, "message", message_id) for _ in range(2)]
    else:
        repeated = [await phone.send(chat, "steer", message_id) for _ in range(2)]
    assert [answer.status_code for answer in repeated] == [202, 202]
    await phone.end_turn(chat)
    parts = HarnessPart.objects.filter(message__session_id=chat, type="steer")
    assert [part.output async for part in parts] == ([] if stopped else ["again"])
    assert (await phone.prompts(chat))[2:] == (["again"] if stopped else [])


async def test_a_steer_the_turn_has_arrives_once_although_its_queue_is_not_saved(
    phone: Phone, monkeypatch: pytest.MonkeyPatch
) -> None:
    save, failures = SteeringSnapshotRepository.set, [DataError("broken")]

    def fail_once(session_id: uuid.UUID, entries: list[dict[str, str]]) -> None:
        if failures:
            raise failures.pop()
        save(session_id, entries)

    chat, message_id = await phone.chat(), uuid.uuid4()
    await phone.send(chat, "message", uuid.uuid4(), prompt="work")
    monkeypatch.setattr(SteeringSnapshotRepository, "set", staticmethod(fail_once))
    answers = [await phone.send(chat, "steer", message_id) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [202, 202]
    await phone.end_turn(chat)
    parts = HarnessPart.objects.filter(message__session_id=chat, type="steer")
    assert [part.output async for part in parts] == ["again"]


async def test_a_repeated_message_is_answered_but_not_sent_twice(phone: Phone) -> None:
    chat, message_id = await phone.chat(), uuid.uuid4()
    first = await phone.send(chat, "message", message_id)
    assert (first.status_code, first.json()["status"]) == (202, "busy")
    # Another message is refused while the chat works; this one is not.
    assert (await phone.send(chat, "message", uuid.uuid4())).status_code == 409
    assert (await phone.send(chat, "message", message_id)).status_code == 202
    await phone.end_turn(chat)
    late = await phone.send(chat, "message", message_id)
    assert (late.status_code, late.json()["status"]) == (202, "idle")
    assert await phone.prompts(chat) == ["hello", "again"]


async def test_a_repeat_leaves_the_settings_chosen_since_then(phone: Phone) -> None:
    chat, message_id = await phone.chat(), uuid.uuid4()
    chosen = {"mode": "plan", "model": "fake-model", "reasoning_effort": "low"}
    await phone.send(chat, "message", message_id, **chosen)
    await phone.end_turn(chat)
    switched = await phone.request(
        "PATCH", f"harness/sessions/{chat}/mode", mode="build"
    )
    assert switched.status_code == 200, switched.content
    repeated = await phone.send(chat, "message", message_id, **chosen)
    assert (repeated.status_code, repeated.json()["mode"]) == (202, "build")


async def test_a_steer_that_came_too_late_is_sent_as_a_message(phone: Phone) -> None:
    chat, message_id = await phone.chat(), uuid.uuid4()
    late = await phone.send(chat, "steer", message_id)
    assert (late.status_code, late.json()["code"]) == (409, "no_active_run")
    assert (await phone.send(chat, "message", message_id)).status_code == 202
    # The client missed that answer and starts over with the steer.
    again = await phone.send(chat, "steer", message_id)
    assert (again.status_code, again.json()["code"]) == (409, "message_already_sent")
    assert (await phone.send(chat, "message", message_id)).status_code == 202
    await phone.end_turn(chat)
    assert await phone.prompts(chat) == ["hello", "again"]


async def test_a_message_refused_by_a_working_chat_is_steered_once(
    phone: Phone,
) -> None:
    chat, message_id = await phone.chat(), uuid.uuid4()
    await phone.send(chat, "message", uuid.uuid4(), prompt="work")
    busy = await phone.send(chat, "message", message_id)
    assert (busy.status_code, busy.json()["code"]) == (409, "conflict")
    steers = [await phone.send(chat, "steer", message_id) for _ in range(2)]
    assert [steer.status_code for steer in steers] == [202, 202]
    assert steers[0].json() == steers[1].json()
    # As a message it counts as delivered: the turn takes it in.
    assert (await phone.send(chat, "message", message_id)).status_code == 202
    await phone.end_turn(chat)
    parts = HarnessPart.objects.filter(message__session_id=chat, type="steer")
    assert [part.output async for part in parts] == ["again"]
    assert await phone.prompts(chat) == ["hello", "work"]


async def test_a_repeated_edit_reruns_the_chat_once(phone: Phone) -> None:
    chat, message_id = await phone.chat(), uuid.uuid4()
    prompt = await HarnessMessage.objects.aget(session_id=chat, role="user")
    edit = f"messages/{prompt.id}/edit"
    first = await phone.send(chat, edit, message_id, prompt="better")
    assert first.status_code == 202, first.content
    await phone.end_turn(chat)
    calls = len(phone.provider.calls)
    assert (
        await phone.send(chat, edit, message_id, prompt="better")
    ).status_code == 202
    assert await phone.prompts(chat) == ["better"]
    assert len(phone.provider.calls) == calls


async def test_clients_that_send_no_id_and_broken_ids(phone: Phone) -> None:
    chat = await phone.chat()
    path = f"harness/sessions/{chat}/message"
    assert (await phone.post(path, prompt="old app")).status_code == 202
    assert (await phone.post(path, prompt="old app")).status_code == 409
    broken = await phone.post(path, prompt="hi", client_message_id="message-1")
    assert broken.status_code == 422
    await phone.end_turn(chat)


async def _timeline(phone: Phone, chat: uuid.UUID) -> dict[str, Any]:
    answer = await phone.request("GET", f"harness/sessions/{chat}/timeline")
    assert answer.status_code == 200, answer.content
    return answer.json()


async def test_a_client_recognises_its_messages_in_the_chat(phone: Phone) -> None:
    """Whoever got no answer sees by the ids what arrived, equal words or not."""
    opened, sent, steered = (uuid.uuid4() for _ in range(3))
    created = await phone.create(opened)
    chat = uuid.UUID(created.json()["id"])
    await phone.end_turn(chat)
    phone.provider.release.clear()
    phone.provider.entered.clear()
    await phone.send(chat, "message", sent, prompt="hello")
    await asyncio.wait_for(phone.provider.entered.wait(), 3)
    queued = await phone.send(chat, "steer", steered, prompt="hello")
    assert queued.json()["client_message_ids"] == [str(steered)]
    [waiting] = (await _timeline(phone, chat))["steers"]
    assert waiting["client_message_ids"] == [str(steered)]
    await phone.end_turn(chat)
    messages = (await _timeline(phone, chat))["messages"]
    assert [row["client_message_ids"] for row in messages if row["role"] == "user"] == [
        [str(opened)],
        [str(sent)],
    ]
    [steer] = [
        part for row in messages for part in row["parts"] if part["type"] == "steer"
    ]
    assert steer["display"]["client_message_ids"] == [str(steered)]


async def test_a_repeated_stop_leaves_the_run_that_started_since(phone: Phone) -> None:
    chat, stop = await phone.chat(), uuid.uuid4()
    abort = f"harness/sessions/{chat}/abort"
    await phone.send(chat, "message", uuid.uuid4())
    stopped = await phone.post(f"{abort}?client_request_id={stop}")
    assert (stopped.status_code, stopped.json()["status"]) == (200, "idle")
    await phone.send(chat, "message", uuid.uuid4())
    late = await phone.post(f"{abort}?client_request_id={stop}")
    assert (late.status_code, late.json()["status"]) == (200, "busy")
    another = await phone.post(f"{abort}?client_request_id={uuid.uuid4()}")
    assert another.json()["status"] == "idle"


async def test_a_repeated_withdrawal_gets_the_message_again(
    phone: Phone, api_setup: dict[str, Any]
) -> None:
    chat = await phone.chat()
    skill = await sync_to_async(personal_skill)(api_setup["owned"], "Brief", "Short.")
    await phone.send(chat, "message", uuid.uuid4())
    steer = await phone.send(
        chat, "steer", uuid.uuid4(), prompt="never mind", skill_ids=[str(skill.id)]
    )
    path = f"harness/sessions/{chat}/steer/{steer.json()['id']}"
    chosen = f"{path}?client_request_id={uuid.uuid4()}"
    first, second = [await phone.request("DELETE", chosen) for _ in range(2)]
    assert (first.status_code, first.json()) == (200, steer.json())
    assert first.json()["skill_ids"] == [str(skill.id)]
    assert (second.status_code, second.json()) == (200, first.json())
    # Someone who asks anew learns that it is gone.
    assert (await phone.request("DELETE", path)).status_code == 404
