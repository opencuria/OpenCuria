"""Pinned official Codex app-server engine, scoped to one fenced workspace lease."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any

import structlog

from apps.harness.access.base import sanitize_exec_workdir
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, HandoverFailedError
from apps.harness.engines.shared.session import SessionRefusedError
from apps.harness.engines.shared.session_files import SessionFiles
from apps.harness.engines.shared.tasks import (
    cancel_current_task,
    finish_shielded,
    insist,
)
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import LLMMessage

from .app_server import CodexAppServer
from .carry import open_turn
from .catalog import CODEX_VERSION, codex_provider
from .configuration import config_file, runtime_argv, runtime_settings
from .continuation import NOTE_NAME
from .departure import TurnDeparture
from .errors import (
    BROKEN_OFF,
    NOT_BEGUN,
    CodexRecoveryError,
    CodexTurnError,
    FailureReason,
)
from .handover import CodexHandover
from .home import THREADS, home_action
from .media import user_input
from .protocol import (
    CodexEventBufferError,
    CodexProtocol,
    CodexProtocolError,
    CodexRPCError,
    Message,
)
from .rate_limits import exhausted_until, limits_in
from .skills import materialize_skills
from .steers import SteerFeed
from .tools import CodexToolPlan, plan_tools
from .turn import TurnLaunch, TurnProcess, validated_binary

log = structlog.get_logger(__name__)


class CodexEngine(CodexHandover):
    """Drive one official app-server turn under a durable workspace owner fence."""

    async def run(
        self,
        prompt: str,
        agent: str,
        model: str,
        mode: str = "build",
        opts: RunOptions | None = None,
    ) -> RunResult:
        """Run one turn at a time in the thread of the chat."""
        if self._running:
            raise RuntimeError("Codex engine already running")
        self._running = True
        try:
            return await self._run(prompt, agent, model, mode, opts or RunOptions())
        finally:
            self._running = False

    async def _run(
        self, prompt: str, agent_name: str, model: str, mode: str, opts: RunOptions
    ) -> RunResult:
        """Compose context, launch or resume, execute, and fence the cleanup."""
        provider = self._start_turn(prompt, get_agent(agent_name), model, mode, opts)
        process = self._open_process()
        try:
            result = process.result = await self._execute(prompt, provider, process)
        except BaseException as exc:
            process.error = exc
            await self._abort(exc, process)
            raise
        finally:
            try:
                await finish_shielded(
                    self._cleanup(process),
                    propagate_cancel=process.error is None,
                )
            except BaseException:
                if process.error is None:
                    raise
        return result

    def _start_turn(
        self,
        prompt: str,
        agent: AgentDefinition,
        model: str,
        mode: str,
        opts: RunOptions,
    ) -> str:
        """Validate the turn, set its run inputs and reset turn state."""
        if mode not in {"plan", "build"} or not (prompt.strip() or opts.resume):
            raise ValueError("Codex requires a prompt and build|plan mode")
        self.opts, self.agent, self.model, self.mode = opts, agent, model, mode
        if agent.name == "computeruse" or agent.mode == "hidden":
            raise ValueError("Codex does not support computeruse or hidden agents")
        if opts.depth < 0 or opts.depth > opts.max_depth:
            raise ValueError("Codex subagent depth exceeded")
        provider = codex_provider(model, self.engine_state)
        if provider != self.auth.provider_id:
            raise ValueError("Codex account and model provider mismatch")
        self._resumed = resumed = (
            open_turn(opts.resume, self.session.id) if opts.resume else None
        )
        opts.once_approved = set(resumed.once_approved) if resumed else set()
        self.terminal = asyncio.Event()
        self._begun = False
        self.turn_id = ""
        self.status = None
        self._signed_out = False
        self._rate_limits = {}
        self._stopping = False
        self.invoker.begin_turn(resumed.put_off if resumed else ())
        return provider

    def _plan_tools(self) -> CodexToolPlan:
        """Plan the turn's dynamic and relayed tools and remember who owns calls."""
        plan = plan_tools(
            self.tools,
            self.invoker.schemas(),
            engine_state=self.engine_state,
            resumed=bool(self.session.id),
            session_id=self.opts.session_id,
        )
        self.allowed = plan.allowed
        self.native_managed_tools = plan.native_managed_tools
        self.mcp_calls.reset()
        return plan

    def _readonly(self) -> bool:
        """Return whether native tools must stay read-only this turn.

        Native YOLO tools cannot consult arbitrary OpenCuria per-call rules.
        With any explicit policy layer, disable native shell and keep native
        edits read-only; managed tools retain the exact common evaluator.
        """
        restricted = self.evaluator is not None and self.evaluator.has_rules
        return (
            self.agent.name in {"plan", "explore"}
            or (self.agent.name == "build" and self.mode == "plan")
            or restricted
        )

    async def _prepare_launch(self, prompt: str, provider: str) -> TurnLaunch:
        """Find the thread; build the turn's tools, settings, input and binary."""
        opts = self.opts
        await self.session.locate(
            SessionFiles(self.accessor, THREADS, opts.session_id),
            adopted=self._resumed is not None,
        )
        self.thread_id = self.session.id
        cwd = sanitize_exec_workdir(opts.cwd)
        guest = guest_of(self.accessor)
        # JSON-RPC payloads reach native Codex unconverted: send its own cwd.
        native_cwd = guest.to_native_path(cwd)
        plan = self._plan_tools()
        readonly = self._readonly()
        settings, provider_name, wire_model = runtime_settings(
            self.auth,
            self.model,
            readonly=readonly,
            native_plan=plan.native_plan,
            native_shell=guest.native_shell,
        )
        # This is an authorized disposable workspace. Let Codex discover its
        # native project instructions, skills, MCP servers and configuration.
        settings["projects"] = {native_cwd: {"trust_level": "trusted"}}
        instructions = opencuria_context(self.agent, guest)
        if opts.authorize_file_read is None:
            opts.authorize_file_read = self._authorize_read
        binary = validated_binary(
            await self.accessor.ensure_runtime_artifact("codex-agent", CODEX_VERSION),
            guest,
        )
        return TurnLaunch(
            provider=provider,
            cwd=cwd,
            native_cwd=native_cwd,
            plan=plan,
            readonly=readonly,
            settings=settings,
            provider_name=provider_name,
            wire_model=wire_model,
            instructions=instructions,
            content=await self._turn_input(prompt),
            binary=binary,
        )

    async def _turn_input(self, prompt: str) -> list[dict[str, Any]]:
        """Return the prompt, or what the model did not read of an adopted turn."""
        opts, resumed = self.opts, self._resumed
        self._image_history = list(opts.history)
        if resumed is not None:
            messages = [await self._message_input(entry) for entry in resumed.unread]
            return [part for message in messages for part in message]
        self._image_history.append(LLMMessage(role="user", content=prompt))
        told = self.session.told(opts.history)
        return await user_input(
            prompt,
            accessor=self.accessor,
            opts=replace(opts, history=told) if told else opts,
            include_history=bool(told),
        )

    def _open_process(self) -> TurnProcess:
        """Create the turn's lease, app-server and fresh projection state."""
        lease = DesktopLease(
            self.accessor,
            kind="agent",
            owner_id=str(uuid.UUID(self.opts.session_id)),
            on_failure=cancel_current_task(),
        )
        process = TurnProcess(
            lease=lease,
            server=CodexAppServer(self.accessor, lease, self._server_request),
        )
        self.projector = self._create_projector()
        if self._resumed is not None:
            self.projector.children.update(self._resumed.subagents)
        self.stream = self._create_stream()
        return process

    async def _execute(
        self, prompt: str, provider: str, process: TurnProcess
    ) -> RunResult:
        """Launch or resume the thread, run one turn and return its result."""
        # Nobody else works with the files of the chat from here on.
        await process.lease.reserve()
        await self._owner(process.lease, "reserved")
        launch = await self._prepare_launch(prompt, provider)
        rpc = process.rpc = await self._launch(launch, process)
        await self._open_thread(launch, rpc)
        steers = process.steers = SteerFeed(
            self.opts.pause, self.opts.steering, self._message_input
        )
        await self._begin_turn(launch, rpc, steers)
        departure = process.departure = self._watch_departure(launch, rpc)
        steers.start(rpc, self.thread_id, self.turn_id)
        if await self._follow(rpc, departure, steers):
            return await self._hand_over(departure, steers)
        await departure.stop()
        await steers.finish()
        if self.opts.steering:
            self.opts.steering.end_feed()
        await self.invoker.finish_skipped()
        return self._result()

    async def _begin_turn(
        self, launch: TurnLaunch, rpc: CodexProtocol, steers: SteerFeed
    ) -> None:
        """Start the turn, or go on with the one another worker interrupted."""
        params: Message = {
            "threadId": self.thread_id,
            "input": launch.content,
            "model": launch.wire_model,
            "effort": self.effort or None,
            "approvalPolicy": "never",
            "sandboxPolicy": {
                "type": "readOnly" if launch.readonly else "dangerFullAccess"
            },
            "cwd": launch.native_cwd,
        }
        if self._resumed is None:
            await self._send({"type": "step_start", "step": 1})
        else:
            params["clientUserMessageId"] = steers.expect(self._resumed.unread)
            params["additionalContext"] = {
                NOTE_NAME: {"value": self._resumed.note, "kind": "application"}
            }
        await self.session.begin(
            self.thread_id,
            {
                "provider_id": launch.provider,
                "codex_tools": launch.plan.fingerprint,
                "codex_dynamic_tools": launch.plan.thread_dynamic,
            },
        )
        self._begun = True
        try:
            response = await rpc.request("turn/start", params)
        except CodexRPCError:
            # Codex carried nothing out.
            self._begun = False
            await self.session.withdraw(self.engine_state)
            raise
        self.turn_id = response["turn"]["id"]

    async def _follow(
        self, rpc: CodexProtocol, departure: TurnDeparture, steers: SteerFeed
    ) -> bool:
        """Project the turn to its end; return whether it goes on elsewhere."""
        gate = self.opts.pause
        try:
            while not self.terminal.is_set():
                message = await rpc.event()
                self.stream.whole_text_only = gate.leaving
                await self._notification(message)
                if not gate.leaving:
                    method, params = message["method"], message.get("params", {})
                    steers.observe(method, params)
                    departure.point.observe(method, params)
                steers.check()
        except CodexProtocolError:
            # Whatever ends the process of a turn that rests loses nothing.
            if not gate.leaving:
                raise
        except CodexTurnError as exc:
            if exc.reason is FailureReason.USAGE_LIMIT:
                exc.retry_at = await self._usage_reset(rpc)
            raise
        return gate.leaving and self.status != "completed"

    async def _usage_reset(self, rpc: CodexProtocol) -> datetime | None:
        """Return when the ChatGPT account may be used again, if anybody knows.

        The answer that names the limit reached often leaves out when it resets.
        """
        known = exhausted_until(self._rate_limits)
        if known is not None or self.auth.provider_id != "chatgpt":
            return known
        try:
            answer = await rpc.request(
                "account/rateLimits/read", {"excludeResetCreditDetails": True}
            )
        except (CodexProtocolError, TimeoutError):
            log.info("codex_usage_reset_unknown", exc_info=True, secret_safe=True)
            return None
        return exhausted_until(limits_in(answer, self._rate_limits.get("limitId")))

    async def _launch(self, launch: TurnLaunch, process: TurnProcess) -> CodexProtocol:
        """Prepare the home and start the app-server.

        A turn that goes on keeps the skills it began with.
        """
        home = self.session.home
        if self._resumed is None:
            await materialize_skills(self.accessor, home, self.opts.skills)
        launch.settings.update(
            await process.server.start_relays(
                launch.plan, self._invoke_managed_mcp, launch.cwd
            )
        )
        await home_action(
            self.accessor,
            "config",
            home,
            base64.b64encode(config_file(launch.settings).encode()).decode(),
        )
        return await process.server.launch(
            runtime_argv(launch.binary, launch.settings),
            launch.cwd,
            {"CODEX_HOME": home, **self.auth.secret_env},
            self.auth,
        )

    async def _open_thread(self, launch: TurnLaunch, rpc: CodexProtocol) -> None:
        """Resume the bound thread or start a new one with its dynamic tools.

        Raises:
            HandoverFailedError: When Codex refuses the thread of an adopted turn.
            SessionRefusedError: When it refuses that of the chat.
        """
        params: Message = {
            "model": launch.wire_model,
            "modelProvider": launch.provider_name,
            "cwd": launch.native_cwd,
            "approvalPolicy": "never",
            "sandbox": "read-only" if launch.readonly else "danger-full-access",
            "config": launch.settings,
            "developerInstructions": launch.instructions,
            "runtimeWorkspaceRoots": [launch.native_cwd],
        }
        if self.session.id:
            # With its turns the answer holds every image of the chat in one line.
            params |= {"threadId": self.session.id, "excludeTurns": True}
            try:
                response = await rpc.request("thread/resume", params)
            except CodexRPCError as exc:
                if self._resumed is not None:
                    raise HandoverFailedError("Codex refused its thread") from exc
                await self.session.forget(self.engine_state)
                raise SessionRefusedError("Codex") from exc
        else:
            response = await rpc.request(
                "thread/start",
                {
                    **params,
                    "dynamicTools": launch.plan.dynamic_schemas,
                    "historyMode": "paginated",
                },
            )
        self.thread_id = str(uuid.UUID(response["thread"]["id"]))

    async def _abort(self, exc: BaseException, process: TurnProcess) -> None:
        """Interrupt a cancelled turn; map protocol failures to recovery errors."""
        cancelled = isinstance(exc, asyncio.CancelledError)
        self._stopping = cancelled
        rpc = process.rpc
        if cancelled and rpc and self.turn_id and not self.terminal.is_set():
            await finish_shielded(self._interrupt(rpc))
        if isinstance(exc, CodexProtocolError):
            if not self._begun:
                raise CodexRecoveryError(NOT_BEGUN) from None
            detail = (
                " (event buffer limit exceeded)"
                if isinstance(exc, CodexEventBufferError)
                else ""
            )
            raise CodexRecoveryError(
                f"Codex protocol failed{detail}; " + BROKEN_OFF
            ) from None

    async def _interrupt(self, rpc: CodexProtocol) -> None:
        """Request interruption and briefly drain terminal notifications."""
        try:
            # A turn on its way out was interrupted already.
            with contextlib.suppress(CodexRPCError):
                await rpc.request(
                    "turn/interrupt",
                    {"threadId": self.thread_id, "turnId": self.turn_id},
                )
            async with asyncio.timeout(5):
                while not self.terminal.is_set():
                    await self._notification(await rpc.event())
        except Exception:
            # Best effort while stopping: cleanup still fences the process tree.
            log.info("codex_interrupt_unconfirmed", exc_info=True, secret_safe=True)

    async def _cleanup(self, process: TurnProcess) -> None:
        """Fence process death before the turn counts as over."""
        if process.departure:
            await process.departure.stop()
        if process.steers:
            await process.steers.abandon()
        if process.result and process.result.finish_reason == HANDOVER_FINISH:
            await self._end_departed(process)
            return
        # Closing marks the protocol as failed.
        over = self._saw_the_end(process)
        await self._release(process)
        error, callback_error = process.error, process.callback_error
        if callback_error and error is None:
            raise callback_error
        if over and callback_error is None:
            await self.session.settle()
        if error is None:
            # A cancelled turn keeps its cancellation and invents no usage.
            await self._send(self.stream.step_finish_event())

    def _saw_the_end(self, process: TurnProcess) -> bool:
        """Return whether Codex reported how the turn ended, whatever way that was.

        An uncertain RPC (including an in-flight steer) leaves something of an
        unfinished turn open, even if its end was reported earlier.
        """
        if process.result is not None:
            return True
        rpc = process.rpc
        return (
            self.terminal.is_set()
            and rpc is not None
            and rpc.failure is None
            and process.lease.healthy
        )

    async def _release(self, process: TurnProcess) -> None:
        """Close the app-server and release the lease."""
        lease = process.lease
        process.callback_error = await self._owner_phase(lease, "closing")
        await process.server.close()
        # Runner release confirms all tree members dead even if EOF or
        # stream close itself failed. A runner that is slow or away for a moment
        # must not cost the turn.
        await insist(lease.aclose)
        released = await self._owner_phase(lease, "released")
        process.callback_error = process.callback_error or released
        await self.invoker.finish_abandoned()
        await self.projector.finish()

    async def _owner_phase(self, lease: DesktopLease, phase: str) -> Exception | None:
        """Publish an owner phase during teardown; return its failure, if any.

        The owner limits how long it tries. Less would fail a turn that is done.
        """
        try:
            await self._owner(lease, phase)
        except Exception as exc:
            # Teardown boundary: release continues; the run reports the error.
            log.warning(
                "codex_owner_phase_failed", phase=phase, exc_info=True, secret_safe=True
            )
            return exc
        return None
