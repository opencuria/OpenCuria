"""An execution worker in a process of its own, for tests with several of them.

``python -m tests.apps.harness.support.worker_process`` is the real
``execute_harness`` command with a scripted model, without runners and with
short intervals. :mod:`~tests.apps.harness.execution.process_fixtures` starts it.

The model streams words until the test releases the run. The first line of the
prompt names the run; ``entered-<run>`` and ``release-<run>`` are files in
``TEST_STATE_DIR``. A second line is a question the model asks the user first. The
tests also start the one of an earlier release (``OLDER_RELEASE``), so all of this
stays within a major version.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import django

if TYPE_CHECKING:
    from apps.harness.providers.base import ProviderAdapter

#: Seconds without a beat after which a worker looks dead, and how long the
#: others watch that. A loaded test machine may delay a beat for a while.
DEAD_AFTER = 2.0
DEAD_OBSERVED = 2.0
#: How long a worker that is stopped waits for a run that reaches no safe point.
STOP_HANDOVER = 5.0
#: How often the model produces a word.
WORD_SECONDS = 0.02


def _question_call(question: str) -> dict[str, object]:
    arguments = json.dumps({"questions": [{"question": question}]})
    return {"index": 0, "id": "ask", "name": "question", "arguments": arguments}


def _provider(state: Path) -> ProviderAdapter:
    from apps.harness.providers.base import (
        ChatOptions,
        Delta,
        LLMMessage,
        ToolSchema,
        Usage,
    )
    from tests.apps.harness.support.fakes import FakeProvider

    class HeldModel(FakeProvider):
        """Streams until the run is released, then ends its answer."""

        async def chat_stream(
            self,
            model: str,
            messages: list[LLMMessage],
            tools: list[ToolSchema],
            opts: ChatOptions | None = None,
        ) -> AsyncIterator[Delta]:
            del model, tools, opts
            asked = [message for message in messages if message.role == "user"]
            run, *question = str(asked[-1].content).splitlines()
            (state / f"entered-{run}").touch()
            if question and messages[-1] is asked[-1]:
                yield Delta(tool_calls=(_question_call(question[0]),))
                yield Delta(usage=Usage(0, 0, 0))
                return
            while not (state / f"release-{run}").exists():
                yield Delta(text="word ")
                await asyncio.sleep(WORD_SECONDS)
            yield Delta(text="done", usage=Usage(0, 0, 0))

    return HeldModel()


async def _nothing(*_args: object) -> None:
    """Stand in for the frontend's events and the runners' transport."""


def _shorten_and_isolate(state: Path) -> None:
    """Replace what the command composes, not what it does."""
    from apps.harness.execution import administration, membership
    from apps.harness.repositories import execution_workers
    from apps.harness.services import HarnessService
    from apps.scheduled_tasks.services.scheduler import SchedulerTiming
    from config import execution

    membership.EXECUTION_DEAD_AFTER_SECONDS = DEAD_AFTER
    administration.EXECUTION_DEAD_AFTER_SECONDS = DEAD_AFTER
    execution_workers.EXECUTION_DEAD_AFTER_SECONDS = DEAD_AFTER
    membership.RUN_HEARTBEAT_SECONDS = 0.5
    execution.create_default_harness_service = lambda: HarnessService(
        provider_factory=lambda _organization: _provider(state), emit=_nothing
    )
    execution.WorkerMembership = partial(
        membership.WorkerMembership,
        timing=membership.MembershipTiming(
            beat=0.2,
            standby_beat=0.2,
            dead_after=DEAD_AFTER,
            dead_observed=DEAD_OBSERVED,
        ),
    )
    execution.WorkerSettings = partial(
        execution.WorkerSettings,
        interval=0.05,
        start_transport=_nothing,
        stop_transport=_nothing,
        stop_handover_seconds=STOP_HANDOVER,
    )
    execution.ScheduledTaskScheduler = partial(
        execution.ScheduledTaskScheduler,
        timing=SchedulerTiming(dispatch=0.2, lease_retry=0.1, lease_renew=0.5),
    )


def main() -> None:
    """Run one worker until it is stopped or replaced."""
    django.setup()
    from django.core.management import call_command

    _shorten_and_isolate(Path(os.environ["TEST_STATE_DIR"]))
    call_command("execute_harness")


if __name__ == "__main__":
    main()
