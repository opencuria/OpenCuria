"""Desktop sessions: viewer leases, lifecycle announcements, clipboard, proxy."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp
import structlog

from src.generated import realtime_runner as protocol
from src.models import DesktopSession
from src.realtime import conform, conform_ack, json_object

from .connection import Connection

logger = structlog.get_logger(__name__)

#: The viewer identity the backend derives; forwarded without replacing it.
_VIEWER_LEASE_FIELDS = ("lease_id", "kind", "owner_id", "revision", "epoch")

#: Answers a viewer task once its lease action succeeded: task id, workspace
#: and the desktop manager's result.
_ViewerReport = Callable[[str, uuid.UUID, Mapping[str, object]], Awaitable[None]]


@dataclass(frozen=True)
class _ViewerTask:
    """A backend task that holds or releases the desktop's viewer lease."""

    name: str
    action: str
    failure: str
    failed_event: str


_START_DESKTOP = _ViewerTask(
    "start_desktop", "hold", "Viewer lease could not be held", "start_desktop_failed"
)
_STOP_DESKTOP = _ViewerTask(
    "stop_desktop",
    "release",
    "Viewer lease cleanup could not be confirmed",
    "stop_desktop_failed",
)


def _generation(value: object) -> int | None:
    """Return a desktop generation, or ``None`` when *value* is none."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _refused_ack(_data: object, error: str) -> protocol.DesktopClipboardAck:
    """Answer an off-contract clipboard call."""
    return {"ok": False, "error": error}


def _refused_tunnel(_data: object, error: str) -> protocol.DesktopProxyWsOpenAck:
    """Answer an off-contract tunnel open, so the browser recovers at once."""
    return {"ok": False, "error": error}


def _bad_request() -> protocol.DesktopProxyHttpResponse:
    """Answer an off-contract proxied HTTP request without touching the guest."""
    return {
        "status": 400,
        "headers": [["Content-Type", "text/plain"]],
        "body": base64.b64encode(b"Bad Request").decode("ascii"),
        "body_encoding": "base64",
    }


def _clipboard_read_options(data: Mapping[str, object]) -> dict[str, bool]:
    """Validate the optional selection copy of a clipboard read request."""
    copy_requested = False
    if "copy_selection" in data:
        copy_selection = data["copy_selection"]
        if not isinstance(copy_selection, bool):
            raise ValueError("copy_selection must be a boolean")
        copy_requested = copy_selection
    shift = data.get("shift")
    if "shift" in data:
        if not isinstance(shift, bool):
            raise ValueError("shift must be a boolean")
        if not copy_requested:
            raise ValueError("shift requires copy_selection")
    if not copy_requested:
        return {}
    if isinstance(shift, bool):
        return {"copy_selection": True, "shift": shift}
    return {"copy_selection": True}


class DesktopHandlers(Connection):
    """Bridge desktop leases and the noVNC proxy to the desktop manager."""

    def _desktop_lifecycle_payload(
        self, workspace_id: uuid.UUID
    ) -> protocol.DesktopProcess | None:
        """Return a desktop:process payload for *workspace_id*, if any."""
        payload: protocol.DesktopProcess | None = None
        try:
            state = self._service.desktop.get_desktop_state_payload(workspace_id)
            if state is not None:
                payload = conform(protocol.DESKTOP_PROCESS, state)
        except Exception:
            logger.exception(
                "desktop_lifecycle_payload_failed",
                workspace_id=str(workspace_id),
            )
        return payload

    @staticmethod
    def _viewer_lease_payload(data: Mapping[str, object]) -> dict[str, object]:
        """Forward the backend-derived viewer identity without replacing it."""
        missing = [
            key
            for key in _VIEWER_LEASE_FIELDS
            if key not in data or data[key] is None or data[key] == ""
        ]
        if missing:
            raise ValueError(
                "Viewer lease identity is missing required fields: "
                + ", ".join(missing)
            )
        for key in ("lease_id", "kind", "owner_id", "epoch"):
            value = data[key]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Viewer lease {key} must be a non-empty string")
        if data["kind"] != "viewer":
            raise ValueError("Viewer tasks require a viewer lease")
        revision = data["revision"]
        if type(revision) is not int or revision < 1:
            raise ValueError("Viewer lease revision must be a positive integer")
        return {
            **{key: data[key] for key in _VIEWER_LEASE_FIELDS},
            **{
                key: data[key]
                for key in ("desktop_width", "desktop_height")
                if key in data
            },
        }

    async def _announce_desktop_change(
        self,
        workspace_id: uuid.UUID,
        before: DesktopSession | None,
        result: Mapping[str, object],
    ) -> None:
        """Publish lifecycle before replies; only invalidate replaced processes."""
        after = self._service.desktop.get_desktop_session(workspace_id)
        stopped = bool(result.get("stopped")) or (before is not None and after is None)
        replaced = after if after is not None and after is not before else None
        ending = stopped and after is None
        previous = before if ending else after
        generation = result.get(
            "generation", previous.generation if previous is not None else None
        )
        epoch = result.get("epoch", self._desktop_epoch)
        if replaced is not None or ending:
            await self._desktop_proxy.close_workspace(
                workspace_id,
                generation=(
                    replaced.generation
                    if replaced is not None
                    else _generation(generation)
                ),
                keep_generation=replaced.generation if replaced is not None else None,
                include_generation=ending,
            )
        # Tunnel closure awaits network effects; lifecycle may move on while
        # suspended. A newer session's own start event owns its fresh route.
        current = self._service.desktop.get_desktop_session(workspace_id)
        if replaced is not None and current is not after:
            return
        if ending and current is not None:
            return
        if current is not None:
            await self._emit_desktop_process(workspace_id)
        else:
            await self._publish_desktop_end(
                workspace_id, result, generation, epoch, ending=ending
            )

    async def _publish_desktop_end(
        self,
        workspace_id: uuid.UUID,
        result: Mapping[str, object],
        generation: object,
        epoch: object,
        *,
        ending: bool,
    ) -> None:
        """Announce a stopped desktop, a released viewer or the live process."""
        if ending:
            ended = {
                "workspace_id": str(workspace_id),
                **result,
                "generation": generation,
                "epoch": epoch,
            }
            await self._emit(
                protocol.DESKTOP_STOPPED, conform(protocol.DESKTOP_STOPPED, ended)
            )
        elif result.get("process_alive") and result.get("generation") is not None:
            released = {
                **result,
                "workspace_id": str(workspace_id),
                "generation": generation,
                "epoch": epoch,
            }
            await self._emit(
                protocol.DESKTOP_VIEWER_RELEASED,
                conform(protocol.DESKTOP_VIEWER_RELEASED, released),
            )
        elif result.get("process_alive"):
            await self._emit_desktop_process(workspace_id)

    async def _emit_desktop_process(self, workspace_id: uuid.UUID) -> None:
        """Send the workspace's live desktop process, if it still has one."""
        state = self._desktop_lifecycle_payload(workspace_id)
        if state is not None:
            await self._emit(protocol.DESKTOP_PROCESS, state)

    async def _announce_observed_change(
        self,
        workspace_id: uuid.UUID,
        before: DesktopSession | None,
        current: protocol.DesktopProcess | None,
    ) -> None:
        """Announce a desktop change the runner observed outside a request."""
        generation = (
            current["generation"]
            if current is not None
            else self._service.desktop.get_desktop_generation(workspace_id)
        )
        await self._announce_desktop_change(
            workspace_id,
            before,
            {
                "stopped": current is None,
                "generation": generation,
                "epoch": self._desktop_epoch,
            },
        )

    async def _maintain_desktop(self, workspace_id: uuid.UUID) -> None:
        """Maintain one workspace's durable owners and announce what changed."""
        desktop = self._service.desktop
        before = desktop.get_desktop_session(workspace_id)
        previous = self._desktop_lifecycle_payload(workspace_id)
        try:
            await desktop.maintain_workspace(workspace_id)
        finally:
            current = self._desktop_lifecycle_payload(workspace_id)
            changed = before is not desktop.get_desktop_session(workspace_id)
            if previous != current or changed:
                if self._sio.connected:
                    await self._announce_observed_change(workspace_id, before, current)
                elif before is not desktop.get_desktop_session(workspace_id):
                    await self._desktop_proxy.close_workspace(workspace_id)

    async def _desktop_lease_tick(self) -> None:
        """Maintain workspaces concurrently without an unbounded task backlog."""
        workspace_ids = await self._service.desktop.maintenance_workspace_ids()
        await self._service.run_desktop_workers(workspace_ids, self._maintain_desktop)

    async def _desktop_lease_loop(self) -> None:
        """Maintain durable owners independently of transport and inventory scans."""
        while True:
            try:
                await self._desktop_lease_tick()
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("desktop_lease_tick_failed")
            await asyncio.sleep(self._settings.desktop_lease_interval)

    def _register_desktop_handlers(self) -> None:
        """Register desktop task, clipboard, proxy and action events."""
        self._on(protocol.TASK_START_DESKTOP, self._on_start_desktop, self._refuse_task)
        self._on(protocol.TASK_STOP_DESKTOP, self._on_stop_desktop, self._refuse_task)
        self._on_call(
            protocol.DESKTOP_CLIPBOARD_WRITE, self._on_clipboard_write, _refused_ack
        )
        self._on_call(
            protocol.DESKTOP_CLIPBOARD_READ, self._on_clipboard_read, _refused_ack
        )
        self._on_call(
            protocol.DESKTOP_PROXY_HTTP_REQUEST,
            self._on_proxy_http_request,
            lambda _data, _error: _bad_request(),
        )
        self._on_call(
            protocol.DESKTOP_PROXY_WS_OPEN, self._on_proxy_ws_open, _refused_tunnel
        )
        self._on(protocol.DESKTOP_PROXY_WS_SEND, self._on_proxy_ws_send)
        self._on(protocol.DESKTOP_PROXY_WS_CLOSE, self._on_proxy_ws_close)
        self._on(
            protocol.HARNESS_DESKTOP_ACTION,
            self._on_harness_desktop_action,
            self._refuse_harness_action,
        )

    async def _refuse_task(self, data: object, error: str) -> None:
        """Answer an off-contract viewer task the backend waits for by task id."""
        task_id = (json_object(data) or {}).get("task_id")
        if isinstance(task_id, str):
            await self._emit(
                protocol.WORKSPACE_ERROR, {"task_id": task_id, "error": error}
            )

    async def _refuse_harness_action(self, data: object, error: str) -> None:
        """Answer an off-contract harness desktop action with its correlation."""
        raw = json_object(data) or {}
        workspace_id, request_id = raw.get("workspace_id"), raw.get("request_id")
        await self._emit(
            protocol.HARNESS_DESKTOP_ACTION_RESULT,
            {
                "workspace_id": workspace_id if isinstance(workspace_id, str) else "",
                "request_id": request_id if isinstance(request_id, str) else "",
                "error": error,
            },
        )

    async def _on_start_desktop(self, data: protocol.DesktopViewerTask) -> None:
        await self._run_viewer_task(_START_DESKTOP, data, self._report_desktop_started)

    async def _on_stop_desktop(self, data: protocol.DesktopViewerTask) -> None:
        await self._run_viewer_task(_STOP_DESKTOP, data, self._report_viewer_released)

    async def _run_viewer_task(
        self, task: _ViewerTask, data: protocol.DesktopViewerTask, report: _ViewerReport
    ) -> None:
        """Hold or release the viewer lease; report a failure as a task error."""
        task_id = data["task_id"]
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        log.info("task_received", task=task.name)
        try:
            lease = self._viewer_lease_payload(data)
            before = self._service.desktop.get_desktop_session(workspace_id)
            result = await self._service.desktop.desktop_action(
                workspace_id, task.action, lease
            )
            if not result.get("ok"):
                raise RuntimeError(task.failure)
            await self._announce_desktop_change(workspace_id, before, result)
            await report(task_id, workspace_id, result)
        except Exception as exc:
            await self._emit(
                protocol.WORKSPACE_ERROR,
                {"task_id": task_id, "error": str(exc)},
            )
            log.exception(task.failed_event)

    async def _report_desktop_started(
        self, task_id: str, workspace_id: uuid.UUID, result: Mapping[str, object]
    ) -> None:
        """Answer a start task once the held desktop process runs."""
        state = self._desktop_lifecycle_payload(workspace_id) or {}
        current = self._service.desktop.get_desktop_session(workspace_id)
        if current is None:
            return
        started = {
            **result,
            **state,
            "task_id": task_id,
            "workspace_id": str(workspace_id),
            "generation": current.generation,
            "epoch": self._desktop_epoch,
        }
        await self._emit(
            protocol.DESKTOP_STARTED, conform(protocol.DESKTOP_STARTED, started)
        )
        logger.info(
            "desktop_started",
            task_id=task_id,
            workspace_id=str(workspace_id),
            port=current.port,
        )

    async def _report_viewer_released(
        self, task_id: str, workspace_id: uuid.UUID, result: Mapping[str, object]
    ) -> None:
        """Answer a stop task with the released viewer's generation."""
        released = {
            **result,
            "task_id": task_id,
            "workspace_id": str(workspace_id),
            "generation": result["generation"],
            "epoch": result["epoch"],
        }
        await self._emit(
            protocol.DESKTOP_VIEWER_RELEASED,
            conform(protocol.DESKTOP_VIEWER_RELEASED, released),
        )

    async def _on_clipboard_write(
        self, data: protocol.DesktopClipboardWrite
    ) -> protocol.DesktopClipboardAck:
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(workspace_id=str(workspace_id))
        try:
            await self._service.desktop.write_desktop_clipboard(
                workspace_id, data["text"]
            )
        except Exception as exc:
            log.exception("desktop_clipboard_write_failed")
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    async def _on_clipboard_read(
        self, data: protocol.DesktopClipboardRead
    ) -> protocol.DesktopClipboardAck:
        workspace_id: uuid.UUID | None = None
        try:
            workspace_id = uuid.UUID(data["workspace_id"])
            text = await self._service.desktop.read_desktop_clipboard(
                workspace_id, **_clipboard_read_options(data)
            )
        except Exception as exc:
            logger.exception(
                "desktop_clipboard_read_failed",
                workspace_id=str(workspace_id) if workspace_id else None,
            )
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "text": text}

    async def _on_proxy_http_request(
        self, data: protocol.DesktopProxyHttpRequest
    ) -> protocol.DesktopProxyHttpResponse:
        workspace_id = uuid.UUID(data["workspace_id"])
        return await self._desktop_proxy.fetch_http(workspace_id, data["path"])

    async def _on_proxy_ws_open(
        self, data: protocol.DesktopProxyWsOpen
    ) -> protocol.DesktopProxyWsOpenAck:
        workspace_id = uuid.UUID(data["workspace_id"])
        tunnel_id = data["tunnel_id"]
        try:
            opened = await self._desktop_proxy.open_tunnel(
                workspace_id, tunnel_id, data.get("subprotocols", [])
            )
            return conform_ack(protocol.DESKTOP_PROXY_WS_OPEN, opened)
        except (aiohttp.ClientError, OSError, RuntimeError, ValueError):
            # Always ACK a failed handshake so the browser can recover
            # immediately instead of waiting for the control RPC timeout.
            logger.warning(
                "desktop_proxy_ws_open_failed",
                workspace_id=str(workspace_id),
                tunnel_id=tunnel_id,
            )
            return {"ok": False, "error": "Desktop connection unavailable"}

    async def _on_proxy_ws_send(self, data: protocol.DesktopProxyWsSend) -> None:
        await self._desktop_proxy.send(
            data["tunnel_id"],
            text=data.get("text"),
            data=data.get("data"),
            encoding=data.get("encoding"),
        )

    async def _on_proxy_ws_close(self, data: protocol.DesktopProxyWsClose) -> None:
        await self._desktop_proxy.close_tunnel(data["tunnel_id"])

    async def _on_harness_desktop_action(
        self, data: protocol.HarnessDesktopAction
    ) -> None:
        workspace_id = uuid.UUID(data["workspace_id"])
        request_id = data["request_id"]
        task = asyncio.create_task(
            self._run_harness_desktop_action(
                workspace_id, request_id, data["action"], dict(data.get("args", {}))
            )
        )
        self._running_tasks[f"harness:{request_id}"] = task
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _run_harness_desktop_action(
        self,
        workspace_id: uuid.UUID,
        request_id: str,
        action: str,
        args: dict[str, Any],
    ) -> None:
        """Run one harness desktop action and send its result."""
        try:
            before = self._service.desktop.get_desktop_session(workspace_id)
            result = await self._service.desktop.desktop_action(
                workspace_id, action, args
            )
            if action in {"hold", "release"} and result.get("ok"):
                await self._announce_desktop_change(workspace_id, before, result)
            reply = {
                "workspace_id": str(workspace_id),
                "request_id": request_id,
                **result,
            }
            await self._emit(
                protocol.HARNESS_DESKTOP_ACTION_RESULT,
                conform(protocol.HARNESS_DESKTOP_ACTION_RESULT, reply),
            )
        except asyncio.CancelledError:
            # Cancelled via harness:cancel: no result is emitted;
            # the backend waiter cleans up via its cancel path.
            raise
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_DESKTOP_ACTION_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "error": str(exc),
                },
            )
            logger.exception("harness_desktop_action_failed")
        finally:
            self._running_tasks.pop(f"harness:{request_id}", None)
