"""Real service -> durable owner -> registry -> pinned CLI -> local Responses.

Only workspace transport, the model catalog and provider HTTP are local fixtures.
No engine, execution, account authorization or repository is mocked.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.db import OperationalError

from apps.harness import tools as harness_tools
from apps.harness.contracts.runs import NewSession
from apps.harness.engines.codex.errors import (
    BROKEN_OFF,
    NOT_BEGUN,
    CodexTurnError,
    FailureReason,
)
from apps.harness.engines.shared import tasks
from apps.harness.engines.shared.session_files import SESSIONS_ROOT
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.engine_turns import HarnessEngineRepository
from common.exceptions import ConflictError
from tests.apps.harness.engines.codex.chatgpt_fixtures import chatgpt_session
from tests.apps.harness.engines.codex.codex_fixtures import responses_stream
from tests.apps.harness.engines.codex.service_fixtures import (
    Responses,
    assert_settled,
    cold_service,
    finish,
    native_delegation,
    new_session,
    start,
)
from tests.apps.harness.support.helpers import wait_for_part
from tests.support.rendered_logs import rendered_logs

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]


async def test_managed_write_usage_and_cold_followup(runtime):
    data = runtime
    data.provider.script = [
        Responses.tool(),
        Responses.text(),
        Responses.text("Cold resumed."),
    ]
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant)
    assert assistant.content == "Root done."
    assert assistant.finish == "stop"
    assert data.accessor.path("/workspace/note.txt").read_text() == "local"
    assert session.tokens == assistant.tokens
    assert assistant.tokens == {"prompt": 20, "completion": 10, "total": 30}
    context = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "context_length": 258400,
    }
    finished = HarnessPart.objects.get(message=assistant, type="step-finish")
    assert finished.meta["context"] == finished.display["context"] == context
    live_context = [
        payload
        for name, payload in data.events
        if name == "harness.part_updated"
        and payload["message_id"] == str(assistant.id)
        and "context" in payload["delta"]
    ]
    assert len(live_context) == 3  # Two live requests and the final step.
    assert live_context[0]["delta"] == {"context": context}
    assert live_context[-1]["delta"]["context"] == context
    start = HarnessPart.objects.get(message=assistant, type="step-start")
    assert live_context[0]["part_id"] == str(start.id)
    assert start.display["context"] == context
    assert (
        HarnessPart.objects.filter(
            message=assistant, type="tool", state="completed"
        ).count()
        == 1
    )
    assert (
        "".join(
            HarnessPart.objects.filter(message=assistant, type="text").values_list(
                "output", flat=True
            )
        )
        == assistant.content
    )
    bound = session.engine_state["session"]
    assert bound == {"id": bound["id"], "open": False}
    assert bound["id"]
    first_tokens = session.tokens["total"]
    cold_service(data)
    session = HarnessSession.objects.get(id=session.id)
    second = await finish(data, session, "Continue")
    assert_settled(data, session, second)
    assert second.content == "Cold resumed."
    assert session.engine_state["session"] == bound
    assert session.tokens["total"] == first_tokens + second.tokens["total"]
    assert second.tokens == {"prompt": 10, "completion": 5, "total": 15}
    assert (
        HarnessPart.objects.get(message=second, type="step-finish").display["context"]
        == context
    )
    assert len(data.accessor.opened) == 2
    assert "function_call_output" in json.dumps(data.provider.requests[1])
    assert all(
        r["authorization"] == "Bearer local-secret-key" for r in data.provider.requests
    )
    assert "local-secret-key" not in json.dumps(data.events)


@pytest.mark.parametrize(
    "failure",
    [None, "no-terminal", "binding", "release", "owner"],
    ids=[
        "confirmed",
        "no-terminal",
        "binding-failed",
        "unconfirmed-release",
        "owner-superseded",
    ],
)
async def test_a_stopped_turn_goes_on_in_its_thread_whatever_failed(
    runtime, monkeypatch, failure
):
    """Its end counts as seen only after terminal, release and owner fences."""
    data = runtime
    data.provider.script = [
        Responses.tool("exec_command", cmd="sleep 30", yield_time_ms=1000),
        Responses.text("Continued after Stop."),
    ]
    session = new_session(data)
    assistant, task = await start(data, session)
    await _wait_for_running_tool(assistant, task)
    stream = data.accessor.streams[0]
    stream.drop_terminal = failure == "no-terminal"
    _inject_stop_failure(failure, data, assistant, monkeypatch)
    if failure in {"release", "owner"}:
        with pytest.raises(ConflictError, match="cleanup is pending"):
            await asyncio.wait_for(data.service.abort_run(session.id), 30)
    else:
        await asyncio.wait_for(data.service.abort_run(session.id), 30)
    await asyncio.gather(task, return_exceptions=True)
    session.refresh_from_db()
    assistant.refresh_from_db()
    if failure != "owner":  # Who lost the run only ends its own process.
        assert stream.terminal_statuses == ["interrupted"]
    assert all(s.process.returncode is not None for s in data.accessor.streams)
    if failure in {"release", "owner"}:
        run = HarnessRunRepository.model.objects.get(assistant_message=assistant)
        assert run.status == ("closing" if failure == "release" else "running")
        assert session.status == "busy"
    else:
        assert_settled(data, session, assistant, "interrupted")
        assert assistant.finish == "aborted"
    assert session.engine_state["session"]["open"] is (failure is not None)
    if failure not in {"release", "owner"}:
        monkeypatch.undo()
        await _assert_cold_followup_resumes(data, session, assistant)


async def _wait_for_running_tool(assistant, task) -> None:
    """Wait until the turn's native tool runs (fail early if the run ended)."""
    async with asyncio.timeout(20):
        while not HarnessPart.objects.filter(
            message=assistant, type="tool", state="running"
        ).exists():
            if task.done():
                await task
                assistant.refresh_from_db()
                pytest.fail(assistant.error)
            await asyncio.sleep(0.02)


def _refuse_the_end(_data, _assistant, monkeypatch) -> None:
    store = HarnessEngineRepository.store_engine_state_if_owner

    def refuse(*args, **kwargs):
        return args[3]["session"]["open"] and store(*args, **kwargs)

    monkeypatch.setattr(HarnessEngineRepository, "store_engine_state_if_owner", refuse)


def _leave_release_unconfirmed(data, _assistant, monkeypatch) -> None:
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 0)
    data.accessor.uncertain_releases = math.inf


def _supersede_owner(_data, assistant, _monkeypatch) -> None:
    HarnessRunRepository.model.objects.filter(assistant_message=assistant).update(
        owner_token=uuid.uuid4()
    )


_STOP_FAILURES = {
    "binding": _refuse_the_end,
    "release": _leave_release_unconfirmed,
    "owner": _supersede_owner,
}


def _inject_stop_failure(failure, data, assistant, monkeypatch) -> None:
    """Break the named step of the Stop fence (None and no-terminal need none)."""
    inject = _STOP_FAILURES.get(failure)
    if inject is not None:
        inject(data, assistant, monkeypatch)


async def _assert_cold_followup_resumes(data, session, assistant) -> None:
    """A cold service resumes the stopped thread, told only of an end nobody saw."""
    bound = session.engine_state["session"]
    assert "release" in data.accessor.actions
    cold_service(data)
    session = HarnessSession.objects.get(id=session.id)
    second = await finish(data, session, "Continue after Stop")
    assert_settled(data, session, second)
    assert second.content == "Continued after Stop."
    assert second.finish == "stop"
    assert session.engine_state["session"] == {"id": bound["id"], "open": False}
    told = json.dumps(data.provider.requests[-1]["body"]["input"])
    assert ("Your last turn broke off" in told) is bound["open"]
    assistant.refresh_from_db()
    assert assistant.finish == "aborted"
    assert len(data.accessor.opened) == 2


async def test_a_release_confirmed_late_does_not_fail_a_finished_turn(
    runtime, monkeypatch
):
    monkeypatch.setattr(tasks, "RETRY_SECONDS", 0.01)
    data = runtime
    data.provider.script = [Responses.text("Done.")]
    data.accessor.uncertain_releases = 2
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant)
    assert (assistant.content, assistant.finish) == ("Done.", "stop")
    assert data.accessor.actions.count("release") == 3


async def test_a_database_away_at_the_end_does_not_fail_a_finished_turn(
    runtime, monkeypatch
):
    """The same outage in the middle of a turn does it no harm either."""
    data = runtime
    data.provider.script = [Responses.text("Done.")]
    begin_close = HarnessRunRepository.begin_close_if_owner
    away_until: list[float] = []

    def away(*owner: uuid.UUID) -> bool:
        if not away_until:
            away_until.append(time.monotonic() + 5.5)
        if time.monotonic() < away_until[0]:
            raise OperationalError("away")
        return begin_close(*owner)

    monkeypatch.setattr(HarnessRunRepository, "begin_close_if_owner", away)
    session = new_session(data)
    assistant = await finish(data, session)
    assert away_until
    assert_settled(data, session, assistant)
    assert (assistant.content, assistant.finish) == ("Done.", "stop")


async def test_unconfirmed_runner_release_stays_closing_and_busy(runtime, monkeypatch):
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 0)
    data = runtime
    data.provider.script = [Responses.text()]
    data.accessor.uncertain_releases = math.inf
    session = new_session(data)
    assistant = await finish(data, session)
    run = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert run.status == "closing"
    assert session.status == "busy"
    assert assistant.finish == "error"
    assert session.engine_state["session"]["open"]
    open_run = HarnessRunRepository.get_open_for_session(session.id)
    assert open_run is not None
    assert open_run.id == run.id
    with pytest.raises(ConflictError):
        await start(data, session, "Must not overlap")
    assert len(data.accessor.opened) == 1


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("fail", FailureReason.UNKNOWN),
        (401, FailureReason.SIGN_IN),
        (402, FailureReason.SPENDING_LIMIT),
        (503, FailureReason.CONNECTION),
    ],
)
async def test_a_chat_goes_on_after_a_turn_the_provider_failed(runtime, answer, reason):
    data = runtime
    # Codex asks once more when its key is refused.
    answers = [answer] * (2 if answer == 401 else 1)
    data.provider.script = [*answers, Responses.text("Here again.")]
    session = new_session(data)
    with rendered_logs() as logs:
        assistant = await finish(data, session)
    assert_settled(data, session, assistant, "error")
    assert assistant.finish == "error"
    assert assistant.error == str(CodexTurnError(reason, "openrouter"))
    assert assistant.retry_at is None
    logged = logs.event("codex_turn_failed")
    assert logged["reason"] == reason
    if answer == "fail":
        assert "local provider failure of Bearer [redacted]" in str(logged["error"])
    assert "local-secret-key" not in logs.text + assistant.error
    failed = session.engine_state["session"]
    assert failed["open"] is False, "Codex said how the turn ended"
    assistant = await finish(data, session, "Go on.")
    assert_settled(data, session, assistant)
    assert (assistant.content, assistant.error) == ("Here again.", "")
    assert session.engine_state["session"] == failed
    assert "local-secret-key" not in json.dumps(data.events)


@pytest.mark.parametrize("told", [True, False], ids=["told", "not told"])
async def test_a_reached_usage_limit_says_so_and_when_it_resets(runtime, chatgpt, told):
    data = runtime
    resets_at = int(time.time()) + 30 * 3600
    chatgpt.resets_at = resets_at if told else None
    again = responses_stream("again", Responses.text("Here again.") | {"id": "item"})
    chatgpt.script = [chatgpt.limit_reached(), again]
    session = chatgpt_session(data)
    with rendered_logs() as logs:
        assistant = await finish(data, session)
    assert_settled(data, session, assistant, "error")
    assert assistant.error == str(CodexTurnError(FailureReason.USAGE_LIMIT, "chatgpt"))
    assert assistant.retry_at == (
        datetime.fromtimestamp(resets_at, UTC) if told else None
    )

    (reported,) = [e for s in data.accessor.streams for e in s.terminal_errors]
    assert reported["codexErrorInfo"] == "usageLimitExceeded"
    assert reported["additionalDetails"] is None
    logged = logs.event("codex_turn_failed")
    assert (logged["reason"], logged["kind"]) == ("usage_limit", "usageLimitExceeded")
    assert logged["error"] == reported["message"]
    assert "hit your usage limit" in reported["message"]
    assert reported["message"] not in json.dumps(data.events) + assistant.error

    failed = session.engine_state["session"]
    assert failed["open"] is False
    assistant = await finish(data, session, "Go on.")
    assert_settled(data, session, assistant)
    assert (assistant.content, assistant.error) == ("Here again.", "")
    assert assistant.retry_at is None
    assert session.engine_state["session"] == failed, "the same thread went on"
    assert "Local test" in json.dumps(chatgpt.requests[-1]["input"])
    for secret in (chatgpt.access, "refresh-secret"):
        assert secret not in json.dumps(data.events) + logs.text


@pytest.mark.parametrize("child_tool", [False, True])
async def test_native_codex_child_projection_and_shared_folder(runtime, child_tool):
    data = runtime
    child_call = Responses.tool(
        "exec_command",
        cmd="printf native-child > child-native.txt",
        yield_time_ms=1000,
    )
    native_delegation(data.provider, child_call=child_call if child_tool else None)
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant)
    child = HarnessSession.objects.get(parent=session)
    child_assistant = HarnessMessage.objects.get(session=child, role="assistant")
    child_user = HarnessMessage.objects.get(session=child, role="user")
    assert child_user.content == "NATIVE_CHILD_PROMPT"
    assert child_user.engine_meta["delegation"]["prompt_available"] is True
    assert child.harness_id == "codex"
    assert child.model == session.model
    assert child.created_by_id == session.created_by_id
    assert child.status == "idle"
    assert data.service.run_registry.get(str(child.id)) is None
    assert child_assistant.content == "Child-only answer."
    if child_tool:
        assert (
            data.accessor.path("/workspace/child-native.txt").read_text()
            == "native-child"
        )
        assert HarnessPart.objects.filter(
            message=child_assistant, type="tool", state="completed"
        ).exists()
    assert assistant.content == "Parent-only answer."
    assert (
        HarnessPart.objects.filter(
            message=assistant, type="subtask", state="completed"
        ).count()
        == 1
    )
    assert len(data.accessor.opened) == 1  # Native children share the app-server.
    assert not ProviderTurn.objects.filter(
        assistant_message=assistant, active=True
    ).exists()
    folder = data.accessor.path(f"{SESSIONS_ROOT}/codex/{session.id}")
    assert len(list(folder.glob("*/sessions/**/*.jsonl"))) == 2
    assert "Child-only answer." not in "".join(
        HarnessPart.objects.filter(message=assistant, type="text").values_list(
            "output", flat=True
        )
    )


async def test_parent_stop_cancels_real_child_and_releases_both_owners(runtime):
    data = runtime
    native_delegation(data.provider, block_child=True)
    session = new_session(data)
    assistant, task = await start(data, session)
    await asyncio.wait_for(data.provider.blocked.wait(), 20)
    # Child inference may start before its queued notification reaches the host,
    # and the host creates the child session before the child's assistant message.
    async with asyncio.timeout(10):
        while not HarnessMessage.objects.filter(
            session__parent=session, role="assistant"
        ).exists():
            if task.done():
                await task
                pytest.fail("Native child ended before its timeline was created")
            await asyncio.sleep(0.02)
    child = HarnessSession.objects.get(parent=session)
    child_assistant = HarnessMessage.objects.get(session=child, role="assistant")
    await asyncio.wait_for(data.service.abort_run(session.id), 25)
    await asyncio.gather(task, return_exceptions=True)
    assert_settled(data, session, assistant, "interrupted")
    child.refresh_from_db()
    child_assistant.refresh_from_db()
    assert child.status == "idle"
    assert assistant.finish == "aborted"
    assert child_assistant.finish in {"aborted", "error"}
    assert len(data.accessor.streams) == 1
    assert all(s.process.returncode is not None for s in data.accessor.streams)
    assert not ProviderTurn.objects.filter(
        assistant_message=assistant, active=True
    ).exists()


async def test_revoke_captured_account_does_not_fall_back_to_new_selection(runtime):
    from asgiref.sync import sync_to_async

    data = runtime
    data.provider.script = ["block"]
    session = new_session(data)
    assistant, task = await start(data, session)
    await asyncio.wait_for(data.provider.blocked.wait(), 20)
    second = data.accounts.save_account(
        organization_id=session.organization_id,
        user=data.workspace.created_by,
        provider="openrouter",
        payload={
            "label": "Do not use",
            "api_key": "second-secret",
            "base_url": data.account.config["base_url"],
        },
    )
    data.accounts.select_account(
        session.organization_id, session.created_by_id, "openrouter", second.id
    )
    turn = ProviderTurn.objects.get(assistant_message=assistant)
    assert turn.account_ids == {"openrouter": str(data.account.id)}
    await sync_to_async(data.accounts.delete_account)(
        session.organization_id, session.created_by_id, data.account.id
    )
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), 20)
    assert_settled(data, session, assistant, "interrupted")
    assert "no longer shared" in assistant.error
    assert assistant.finish == "aborted"
    assert len(data.provider.requests) == 1
    assert data.provider.requests[0]["authorization"] == "Bearer local-secret-key"
    assert "second-secret" not in json.dumps(data.events)
    turn.refresh_from_db()
    assert not turn.active


def _corrupt_transport(data, monkeypatch, failure: str, *, after: bytes) -> None:
    """Break the byte transport of the real app-server once it sent *after*."""
    from apps.harness.engines.codex import protocol

    event = {
        "method": "item/agentMessage/delta",
        "params": {"delta": "local-secret-key" * (32 if failure == "bytes" else 1)},
    }
    line = json.dumps(event).encode() + b"\n"
    broken = {
        "malformed": b"not-json local-secret-key\n",
        "count": line * 3,
        "bytes": line,
    }[failure]
    open_process = data.accessor.open_process

    async def corrupted_process(*args, **kwargs):
        stream = await open_process(*args, **kwargs)
        receive = stream.receive

        async def broken_receive():
            if after not in (received := await receive()):
                return received
            if failure != "malformed":
                monkeypatch.setattr(protocol, "MAX_EVENTS", 2)
                monkeypatch.setattr(protocol, "MAX_QUEUE_BYTES", 256)
            return received + broken

        stream.receive = broken_receive
        return stream

    data.accessor.open_process = corrupted_process


@pytest.mark.parametrize("failure", ["malformed", "count", "bytes"])
async def test_failed_process_protocol_leaves_an_open_turn_and_public_recovery(
    runtime: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Nobody knows what a turn did whose app-server is gone."""
    data = runtime
    data.provider.script = ["block"]
    _corrupt_transport(data, monkeypatch, failure, after=b'"turn/started"')
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant, "error")
    assert assistant.error.endswith(BROKEN_OFF)
    assert "protocol failed" in assistant.error
    assert ("event buffer limit exceeded" in assistant.error) is (
        failure != "malformed"
    )
    assert session.engine_state["session"]["open"]
    assert "local-secret-key" not in json.dumps(data.events)


async def test_a_turn_that_never_began_leaves_a_usable_session(
    runtime: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex broke while it started, so nothing was carried out."""
    data = runtime
    open_process = data.accessor.open_process
    _corrupt_transport(data, monkeypatch, "malformed", after=b"{")
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant, "error")
    assert assistant.error == NOT_BEGUN
    assert not session.engine_state.get("session", {}).get("open")
    assert "local-secret-key" not in json.dumps(data.events)

    data.accessor.open_process = open_process
    data.provider.script = [Responses.text("Here I am.")]
    assistant = await finish(data, session, "Again")
    assert_settled(data, session, assistant)
    assert assistant.content == "Here I am."


@pytest.mark.parametrize(
    "unknown", [False, True], ids=["accepted", "acceptance-unknown"]
)
async def test_inflight_steering_is_reserved_and_unknown_delivery_never_replays(
    runtime, unknown
):
    from apps.harness.engines.codex.protocol import CodexProtocolError

    data = runtime
    data.provider.script = ["block", Responses.text("Steered answer.")]
    session = new_session(data)
    assistant, task = await start(data, session)
    await asyncio.wait_for(data.provider.blocked.wait(), 20)
    stream = data.accessor.streams[0]
    send = stream.send
    entered, release = asyncio.Event(), asyncio.Event()

    async def controlled_send(payload):
        if b'"method":"turn/steer"' in payload:
            entered.set()
            await release.wait()
            await send(payload)
            if unknown:
                raise CodexProtocolError(
                    "transport acceptance unknown local-secret-key"
                )
            return
        await send(payload)

    stream.send = controlled_send
    entry = await data.service.steer_run(
        session, "Only once steer", user_id=session.created_by_id
    )
    await asyncio.wait_for(entered.wait(), 5)
    with pytest.raises(ConflictError) as raised:
        await data.service.withdraw_steer(session, entry.id)
    assert raised.value.code == "steer_in_flight"
    assert not HarnessPart.objects.filter(message=assistant, type="steer").exists()
    release.set()
    if not unknown:
        await wait_for_part(assistant.session_id, part_type="steer", within=5)
    data.provider.release.set()
    await asyncio.wait_for(task, 35)
    assert_settled(data, session, assistant, "error" if unknown else "completed")
    assert HarnessPart.objects.filter(
        message=assistant, type="steer", call_id=entry.id
    ).count() == (0 if unknown else 1)
    await asyncio.sleep(0.1)
    assert len(data.accessor.opened) == 1, (
        "unknown acceptance must not become a follow-up"
    )
    assert HarnessMessage.objects.filter(session=session, role="assistant").count() == 1


async def test_chatgpt_runtime_preflight_refresh_exact_account_and_protocol_privacy(
    runtime, monkeypatch
):
    """OAuth is a seam test, not fabricated live ChatGPT authentication."""
    from apps.harness.engines.codex.protocol import CodexProtocol
    from apps.harness.engines.external_runtime import prepare_external_runtime
    from tests.apps.harness.engines.codex.codex_fixtures import QueueStream

    data = runtime
    account = data.accounts.save_account(
        organization_id=data.workspace.organization_id,
        user=data.workspace.created_by,
        provider="chatgpt",
        payload={
            "label": "Captured",
            "access": "old-access-secret",
            "refresh": "refresh-secret",
            "account_id": "exact-upstream-id",
        },
    )
    session = data.service.create_session(
        NewSession(
            workspace_id=data.workspace.id,
            organization_id=account.organization_id,
            user_id=data.workspace.created_by_id,
            prompt="Seam only",
            harness_id="codex",
        ),
    )
    calls, uses = [], []

    async def fresh(org, user, connection, **kwargs):
        calls.append((org, user, connection, kwargs))
        return {
            "access": "preflight-secret" if len(calls) == 1 else "refreshed-secret",
            "refresh": "refresh-secret",
            "account_id": "exact-upstream-id",
        }

    async def use(turn, connection):
        uses.append((turn, str(connection)))

    async def current():
        return None

    monkeypatch.setattr(
        "apps.harness.provider_accounts.chatgpt_credentials.get_fresh_workspace_chatgpt_credentials",
        fresh,
    )
    data.service.register_provider_use = use
    runtime = await prepare_external_runtime(
        register_provider_use=data.service.register_provider_use,
        resolve_engine_auth=data.service.resolve_engine_auth,
        engine_id="codex",
        session=session,
        organization_id=session.organization_id,
        context={
            "account_ids": {"chatgpt": str(account.id)},
            "initiated_by_id": session.created_by_id,
            "provider_turn_id": "captured-turn",
        },
        ensure_current=current,
    )
    # Selection changes after capture cannot redirect the callback.
    data.accounts.select_account(
        session.organization_id, session.created_by_id, "chatgpt", None
    )
    engine = data.service.engine_registry_for_run().create(
        "codex",
        tools=harness_tools.default_tool_registry(),
        accessor=data.accessor,
        **runtime.engine_options,
    )
    stream = QueueStream()
    rpc = CodexProtocol(stream, engine._server_request)
    try:
        await stream.input.put(
            (
                json.dumps(
                    {
                        "id": 71,
                        "method": "account/chatgptAuthTokens/refresh",
                        "params": {"previousAccountId": "exact-upstream-id"},
                    }
                )
                + "\n"
            ).encode()
        )
        response = await asyncio.wait_for(stream.output.get(), 3)
        assert response == {
            "id": 71,
            "result": {
                "accessToken": "refreshed-secret",
                "chatgptAccountId": "exact-upstream-id",
            },
        }
        assert calls == [
            (
                session.organization_id,
                session.created_by_id,
                account.id,
                {},
            ),
            (
                session.organization_id,
                session.created_by_id,
                account.id,
                {"rejected_access_token": "preflight-secret"},
            ),
        ]
        assert uses == [("captured-turn", str(account.id))] * 2
        await stream.input.put(
            b'{"id":72,"method":"account/chatgptAuthTokens/refresh","params":{"previousAccountId":"foreign"}}\n'
        )
        denied = await asyncio.wait_for(stream.output.get(), 3)
        assert denied["id"] == 72
        assert "error" in denied
        assert len(calls) == 2
        assert "secret" not in json.dumps(denied)
        for secret in ("preflight-secret", "refreshed-secret", "refresh-secret"):
            assert secret not in runtime.redact_error("failure " + secret)
            assert secret not in json.dumps(session.engine_state)
            assert secret not in json.dumps(data.events)
    finally:
        await rpc.close()


async def test_superseded_owner_cannot_emit_bind_or_finalize(runtime):
    data = runtime
    data.provider.script = ["block"]
    session = new_session(data)
    assistant, task = await start(data, session)
    await asyncio.wait_for(data.provider.blocked.wait(), 20)
    run = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    original_state = HarnessSession.objects.get(id=session.id).engine_state
    replacement = uuid.uuid4()
    HarnessRunRepository.model.objects.filter(id=run.id).update(owner_token=replacement)
    before_events = len(data.events)
    data.provider.release.set()
    await asyncio.wait_for(task, 35)
    run.refresh_from_db()
    session.refresh_from_db()
    assistant.refresh_from_db()
    assert run.owner_token == replacement
    assert run.status == "running"
    assert session.status == "busy"
    assert session.engine_state == original_state
    assert session.engine_state["session"]["open"]
    assert assistant.content == ""
    assert not assistant.finish
    assert not HarnessPart.objects.filter(message=assistant, type="text").exists()
    assert not any(
        "Released." in json.dumps(event) for event in data.events[before_events:]
    )
    assert all(s.process.returncode is not None for s in data.accessor.streams)
    assert data.service.run_registry.get(str(session.id)) is None
