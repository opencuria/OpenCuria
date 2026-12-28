"""Pinned official Codex app-server engine, scoped to one fenced workspace lease."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from dataclasses import replace
from typing import Any

import structlog

from apps.harness.access.base import sanitize_exec_workdir
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH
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
from .continuation import NOTE_NAME, told
from .departure import TurnDeparture
from .engine_base import FORGOTTEN
from .errors import BROKEN_OFF, NOT_BEGUN, CodexRecoveryError
from .handover import CodexHandover
from .media import user_input
from .protocol import (
    CodexEventBufferError,
    CodexProtocol,
    CodexProtocolError,
    CodexRPCError,
    Message,
)
from .session_store import ThreadCheckpoint, home_for, prepare_home, state_action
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
        """Run one non-overlapping turn, preserving resumable checkpoint identity."""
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
        """Compose context, launch/resume, execute, and fence checkpoint cleanup."""
        provider = self._start_turn(prompt, get_agent(agent_name), model, mode, opts)
        launch = await self._prepare_launch(prompt, provider)
        process = self._open_process()
        try:
            result = process.result = await self._execute(launch, process)
        except BaseException as exc:
            process.error = exc
            await self._abort(exc, process)
            raise
        finally:
            try:
                await finish_shielded(
                    self._cleanup(launch, process),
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
        if self._broke_off():
            # Nobody knows how far its thread came: the chat begins a new one.
            self.external_session_id = self.thread_id = ""
            self.engine_state.update(FORGOTTEN)
        self._resumed = resumed = (
            open_turn(opts.resume, self.external_session_id) if opts.resume else None
        )
        opts.once_approved = set(resumed.once_approved) if resumed else set()
        self.terminal = asyncio.Event()
        self._begun = False
        self.turn_id = ""
        self.status = None
        self._stopping = False
        self.invoker.begin_turn(resumed.put_off if resumed else ())
        return provider

    def _broke_off(self) -> bool:
        """Return whether the last turn of the session ended without a checkpoint."""
        return bool(self.engine_state.get("codex_dirty"))

    def _plan_tools(self) -> CodexToolPlan:
        """Plan the turn's dynamic and relayed tools and remember who owns calls."""
        plan = plan_tools(
            self.tools,
            self.invoker.schemas(),
            engine_state=self.engine_state,
            resumed=bool(self.external_session_id),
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
        """Build the turn's tools, settings, instructions, input and binary."""
        opts = self.opts
        home = home_for(opts.session_id)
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
            home=home,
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
        if not self.external_session_id:
            opts = replace(
                opts, history=told(opts.history, broke_off=self._broke_off())
            )
        self._image_history = list(opts.history)
        if resumed is not None:
            messages = [await self._message_input(entry) for entry in resumed.unread]
            return [part for message in messages for part in message]
        self._image_history.append(LLMMessage(role="user", content=prompt))
        return await user_input(
            prompt,
            accessor=self.accessor,
            opts=opts,
            include_history=not self.external_session_id,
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
        # Later snapshots are absolute thread totals: resumed history is the
        # turn's usage baseline.
        self.stream = self._create_stream(
            self.engine_state.get("codex_usage_total") or {}
        )
        return process

    async def _execute(self, launch: TurnLaunch, process: TurnProcess) -> RunResult:
        """Launch or resume the thread, run one turn and return its result."""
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
        broke_off = self._broke_off()
        if broke_off:
            # A session never exchanges one thread for another.
            await self._forget_thread(broke_off=True)
        # From here on the thread is ahead of its checkpoint.
        await self._bind(
            provider_id=launch.provider,
            codex_dirty=True,
            codex_tools=launch.plan.fingerprint,
            codex_dynamic_tools=launch.plan.thread_dynamic,
        )
        self._begun = True
        try:
            response = await rpc.request("turn/start", params)
        except CodexRPCError:
            # Codex carried nothing out.
            self._begun = False
            if self.external_session_id:
                await self._bind(codex_dirty=False)
            else:
                await self._forget_thread(broke_off=broke_off)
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
        return gate.leaving and self.status != "completed"

    async def _launch(self, launch: TurnLaunch, process: TurnProcess) -> CodexProtocol:
        """Reserve the lease, prepare the managed home and start the app-server."""
        lease = process.lease
        await lease.reserve()
        await self._owner(lease, "reserved")
        await prepare_home(
            self.accessor,
            launch.home,
            ThreadCheckpoint(
                store=self.session_store,
                external_id=self.external_session_id,
                generation=self.engine_state.get("codex_generation"),
            ),
            self.opts.skills,
            adopted=self._resumed is not None,
        )
        launch.settings.update(
            await process.server.start_relays(
                launch.plan, self._invoke_managed_mcp, launch.cwd
            )
        )
        await state_action(
            self.accessor,
            "config",
            launch.home,
            base64.b64encode(config_file(launch.settings).encode()).decode(),
        )
        return await process.server.launch(
            runtime_argv(launch.binary, launch.settings),
            launch.cwd,
            {"CODEX_HOME": launch.home, **self.auth.secret_env},
            self.auth,
        )

    async def _open_thread(self, launch: TurnLaunch, rpc: CodexProtocol) -> None:
        """Resume the bound thread or start a new one with its dynamic tools."""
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
        if self.external_session_id:
            response = await rpc.request(
                "thread/resume", {**params, "threadId": self.external_session_id}
            )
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

    async def _cleanup(self, launch: TurnLaunch, process: TurnProcess) -> None:
        """Fence process death before taking and publishing a checkpoint."""
        if process.departure:
            await process.departure.stop()
        if process.steers:
            await process.steers.abandon()
        if process.result and process.result.finish_reason == HANDOVER_FINISH:
            await self._store_departed(launch, process)
            return
        # Capture protocol health before close deliberately marks it failed.
        interrupted = self._interrupted_cleanly(process)
        transport_error = await self._release(process)
        error, callback_error = process.error, process.callback_error
        if callback_error and error is None:
            raise callback_error
        if (error is None and process.result is not None) or (
            interrupted and callback_error is None and transport_error is None
        ):
            await self._checkpoint(launch.home)
            if error is None:
                # A cancelled turn keeps its cancellation and invents no usage.
                await self._send(self.stream.step_finish_event())
        elif transport_error and error is None:
            raise RuntimeError("Codex process cleanup unconfirmed")

    def _interrupted_cleanly(self, process: TurnProcess) -> bool:
        """Return whether a stopped turn was fully observed and may checkpoint.

        An uncertain RPC (including an in-flight steer) cannot certify a fully
        observed turn, even if a terminal arrived earlier.
        """
        rpc = process.server.rpc
        healthy = rpc is not None and rpc.failure is None and process.lease.healthy
        return (
            isinstance(process.error, asyncio.CancelledError)
            and self.terminal.is_set()
            and self.status in {"interrupted", "completed"}
            and healthy
        )

    async def _release(self, process: TurnProcess) -> Exception | None:
        """Close the app-server and release the lease; return a transport error."""
        lease = process.lease
        process.callback_error = await self._owner_phase(lease, "closing")
        transport_error = await process.server.close()
        # Runner release confirms all tree members dead even if EOF or
        # stream close itself failed. No snapshot precedes this fence, and a
        # runner that is slow or away for a moment must not cost the turn.
        await insist(lease.aclose)
        released = await self._owner_phase(lease, "released")
        process.callback_error = process.callback_error or released
        await self.invoker.finish_abandoned()
        await self.projector.finish()
        return transport_error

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
