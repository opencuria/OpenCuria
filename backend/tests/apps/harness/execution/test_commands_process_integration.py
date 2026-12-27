"""Real independent processes sharing only durable command/conversation storage."""

from __future__ import annotations

import asyncio
import sys
import textwrap

import pytest

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.models.sessions import HarnessMessage
from tests.apps.harness.execution.process_fixtures import (
    BACKEND_ROOT,
    Installation,
    owner_of,
    process_environment,
)
from tests.apps.harness.support.helpers import acreate_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)

#: The request process submits through the durable command facade only.
REQUEST = textwrap.dedent("""
    import asyncio, os, sys, uuid
    from pathlib import Path
    import django
    django.setup()
    from apps.harness.contracts.runs import StartRunOptions
    from apps.harness.execution.service import get_harness_service
    from apps.harness.repositories.sessions import HarnessSessionRepository
    session = HarnessSessionRepository.get_by_id(uuid.UUID(sys.argv[1]))
    options = StartRunOptions(organization_id=session.organization_id)
    message = asyncio.run(
        get_harness_service().start_run(session, "request", options)
    )
    (Path(os.environ["TEST_STATE_DIR"]) / "assistant-id").write_text(str(message.id))
""")


@pytest.fixture
async def installation(tmp_path):
    installation = Installation(tmp_path, HarnessCommandClient(interval=0.02))
    yield installation
    await installation.close()


async def test_a_run_survives_the_process_that_requested_it(
    harness_workspace, installation, tmp_path
):
    """A request exits, the provider continues in another process, then settles."""
    session = await acreate_session(harness_workspace)
    worker = await installation.start("r1")
    request = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        REQUEST,
        str(session.id),
        env=process_environment(tmp_path),
        cwd=BACKEND_ROOT,
        stderr=asyncio.subprocess.PIPE,
    )
    _, errors = await asyncio.wait_for(request.communicate(), 30)
    assert request.returncode == 0, errors.decode()
    await poll_until((tmp_path / "entered-request").exists, within=10, interval=0.02)
    await session.arefresh_from_db()
    assert session.status == "busy"
    # No request process remains. The independent owner completes the turn.
    installation.finish("request")
    message = await HarnessMessage.objects.aget(
        id=(tmp_path / "assistant-id").read_text()
    )
    assert await installation.settled(message) == ("stop", "", "idle")
    await message.arefresh_from_db()
    assert message.content.endswith("done")
    worker.process.terminate()
    assert await worker.end() == 0


async def test_a_new_release_takes_the_work_while_the_old_one_finishes_its_runs(
    harness_workspace, installation
):
    """No run is interrupted, no request refused, and the old worker exits 0."""
    first = await acreate_session(harness_workspace)
    second = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    running = await installation.begin(first, "one")
    old_id = await owner_of(running)

    new = await installation.start("r2")
    await old.reach("draining")
    started = await installation.begin(second, "two")
    new_id = await new.reach("active")
    assert await owner_of(started) == new_id
    assert await owner_of(running) == old_id != new_id

    # A request about the old run reaches its owner, not the active worker.
    steer = await installation.api.steer_run(first, "also this")
    assert steer.content == "also this"
    withdrawn = await installation.api.withdraw_steer(first, steer.id)
    assert withdrawn.id == steer.id
    installation.finish("one")
    assert await installation.settled(running) == ("stop", "", "idle")
    assert await old.end() == 0
    assert await old.row() is None

    assert (await installation.api.abort_run(second.id)).id == second.id
    assert await installation.settled(started) == ("aborted", "aborted by user", "idle")
