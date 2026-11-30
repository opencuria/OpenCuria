"""Desktop sessions: viewer leases, lifecycle announcements, clipboard, proxy."""

from __future__ import annotations

import asyncio
import uuid

import aiohttp
import structlog

from .connection import Connection

logger = structlog.get_logger(__name__)


class DesktopHandlers(Connection):
    """Bridge desktop leases and the noVNC proxy to the desktop manager."""

    def _desktop_lifecycle_payload(self, workspace_id: uuid.UUID) -> dict | None:
        """Return a desktop:process payload for *workspace_id*, if any."""
        try:
            state = self._service.desktop.get_desktop_state_payload(workspace_id)
        except Exception:
            logger.exception(
                "desktop_lifecycle_payload_failed",
                workspace_id=str(workspace_id),
            )
            return None
        return state

    @staticmethod
    def _viewer_lease_payload(data: dict) -> dict:
        """Forward the backend-derived viewer identity without replacing it."""
        required = ("lease_id", "kind", "owner_id", "revision", "epoch")
        missing = [
            key
            for key in required
            if key not in data or data[key] is None or data[key] == ""
        ]
        if missing:
            raise ValueError(
                "Viewer lease identity is missing required fields: "
                + ", ".join(missing)
            )
        for key in ("lease_id", "kind", "owner_id", "epoch"):
            if not isinstance(data[key], str) or not data[key].strip():
                raise ValueError(f"Viewer lease {key} must be a non-empty string")
        if data["kind"] != "viewer":
            raise ValueError("Viewer tasks require a viewer lease")
        if type(data["revision"]) is not int or data["revision"] < 1:
            raise ValueError("Viewer lease revision must be a positive integer")
        return {
            **{key: data[key] for key in required},
            **{
                key: data[key]
                for key in ("desktop_width", "desktop_height")
                if key in data
            },
        }

    async def _announce_desktop_change(
        self, workspace_id: uuid.UUID, before: object, result: dict
    ) -> None:
        """Publish lifecycle before replies; only invalidate replaced processes."""
        after = self._service.desktop.get_desktop_session(workspace_id)
        stopped = bool(result.get("stopped")) or (before is not None and after is None)
        replaced = after is not None and after is not before
        ending = stopped and after is None
        generation = result.get(
            "generation",
            getattr(before, "generation", None)
            if ending
            else getattr(after, "generation", None),
        )
        epoch = result.get("epoch", self._desktop_epoch)
        if replaced or ending:
            await self._desktop_proxy.close_workspace(
                workspace_id,
                generation=(after.generation if replaced else generation),
                keep_generation=after.generation if replaced else None,
                include_generation=ending,
            )
        # Tunnel closure awaits network effects; lifecycle may move on while
        # suspended. A newer session's own start event owns its fresh route.
        current = self._service.desktop.get_desktop_session(workspace_id)
        if replaced and current is not after:
            return
        if ending and current is not None:
            return
        if current is not None:
            state = self._desktop_lifecycle_payload(workspace_id)
            if state is not None:
                await self._sio.emit("desktop:process", state)
        elif ending:
            await self._sio.emit(
                "desktop:stopped",
                {
                    "workspace_id": str(workspace_id),
                    **result,
                    "generation": generation,
                    "epoch": epoch,
                },
            )
        elif result.get("process_alive") and result.get("generation") is not None:
            await self._sio.emit(
                "desktop:viewer_released",
                {
                    **result,
                    "workspace_id": str(workspace_id),
                    "generation": generation,
                    "epoch": epoch,
                },
            )
        elif result.get("process_alive"):
            state = self._desktop_lifecycle_payload(workspace_id)
            if state is not None:
                await self._sio.emit("desktop:process", state)

    async def _desktop_lease_tick(self) -> None:
        """Maintain workspaces concurrently without an unbounded task backlog."""
        desktop = self._service.desktop
        workspace_ids = await desktop.maintenance_workspace_ids()

        async def maintain(workspace_id: uuid.UUID) -> None:
            before = desktop.get_desktop_session(workspace_id)
            previous = self._desktop_lifecycle_payload(workspace_id)
            try:
                await desktop.maintain_workspace(workspace_id)
            finally:
                current = self._desktop_lifecycle_payload(workspace_id)
                if previous != current or before is not desktop.get_desktop_session(
                    workspace_id
                ):
                    if self._sio.connected:
                        await self._announce_desktop_change(
                            workspace_id,
                            before,
                            {
                                "stopped": current is None,
                                "generation": (
                                    current.get("generation")
                                    if current is not None
                                    else desktop.get_desktop_generation(workspace_id)
                                ),
                                "epoch": self._desktop_epoch,
                            },
                        )
                    elif before is not desktop.get_desktop_session(workspace_id):
                        await self._desktop_proxy.close_workspace(workspace_id)

        await self._service.run_desktop_workers(workspace_ids, maintain)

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
        sio = self._sio

        @sio.on("task:start_desktop")
        async def on_start_desktop(data: dict) -> None:
            task_id = data["task_id"]
            workspace_id = uuid.UUID(data["workspace_id"])
            log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
            log.info("task_received", task="start_desktop")

            try:
                lease = self._viewer_lease_payload(data)
                before = self._service.desktop.get_desktop_session(workspace_id)
                result = await self._service.desktop.desktop_action(
                    workspace_id, "hold", lease
                )
                if not result.get("ok"):
                    raise RuntimeError("Viewer lease could not be held")
                await self._announce_desktop_change(workspace_id, before, result)
                state = self._desktop_lifecycle_payload(workspace_id) or {}
                current = self._service.desktop.get_desktop_session(workspace_id)
                if current is None:
                    return
                await sio.emit(
                    "desktop:started",
                    {
                        **result,
                        **state,
                        "task_id": task_id,
                        "workspace_id": str(workspace_id),
                        "generation": current.generation,
                        "epoch": self._desktop_epoch,
                    },
                )
                log.info("desktop_started", port=current.port)
            except Exception as exc:
                await sio.emit(
                    "workspace:error",
                    {"task_id": task_id, "error": str(exc)},
                )
                log.exception("start_desktop_failed")

        @sio.on("task:stop_desktop")
        async def on_stop_desktop(data: dict) -> None:
            task_id = data["task_id"]
            workspace_id = uuid.UUID(data["workspace_id"])
            log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
            log.info("task_received", task="stop_desktop")

            try:
                lease = self._viewer_lease_payload(data)
                before = self._service.desktop.get_desktop_session(workspace_id)
                result = await self._service.desktop.desktop_action(
                    workspace_id, "release", lease
                )
                if not result.get("ok"):
                    raise RuntimeError("Viewer lease cleanup could not be confirmed")
                await self._announce_desktop_change(workspace_id, before, result)
                await sio.emit(
                    "desktop:viewer_released",
                    {
                        **result,
                        "task_id": task_id,
                        "workspace_id": str(workspace_id),
                        "generation": result["generation"],
                        "epoch": result["epoch"],
                    },
                )
            except Exception as exc:
                await sio.emit(
                    "workspace:error",
                    {"task_id": task_id, "error": str(exc)},
                )
                log.exception("stop_desktop_failed")

        @sio.on("desktop:clipboard_write")
        async def on_desktop_clipboard_write(data: dict) -> dict:
            workspace_id = uuid.UUID(data["workspace_id"])
            log = logger.bind(workspace_id=str(workspace_id))
            try:
                await self._service.desktop.write_desktop_clipboard(
                    workspace_id,
                    data.get("text", ""),
                )
                return {"ok": True}
            except Exception as exc:
                log.exception("desktop_clipboard_write_failed")
                return {"ok": False, "error": str(exc)}

        @sio.on("desktop:clipboard_read")
        async def on_desktop_clipboard_read(data: dict) -> dict:
            workspace_id: uuid.UUID | None = None
            try:
                if not isinstance(data, dict):
                    raise TypeError("Invalid clipboard read request")
                workspace_id = uuid.UUID(data["workspace_id"])
                options: dict[str, bool] = {}
                copy_requested = False
                if "copy_selection" in data:
                    if type(data["copy_selection"]) is not bool:
                        raise ValueError("copy_selection must be a boolean")
                    copy_requested = data["copy_selection"]
                if "shift" in data:
                    if type(data["shift"]) is not bool:
                        raise ValueError("shift must be a boolean")
                    if not copy_requested:
                        raise ValueError("shift requires copy_selection")
                if copy_requested:
                    options["copy_selection"] = True
                    if "shift" in data:
                        options["shift"] = data["shift"]
                text = await self._service.desktop.read_desktop_clipboard(
                    workspace_id, **options
                )
                return {"ok": True, "text": text}
            except Exception as exc:
                logger.exception(
                    "desktop_clipboard_read_failed",
                    workspace_id=str(workspace_id) if workspace_id else None,
                )
                return {"ok": False, "error": str(exc)}

        @sio.on("desktop:proxy_http_request")
        async def on_desktop_proxy_http_request(data: dict) -> dict:
            workspace_id = uuid.UUID(data["workspace_id"])
            rest_path = str(data.get("path", "/"))
            return await self._desktop_proxy.fetch_http(workspace_id, rest_path)

        @sio.on("desktop:proxy_ws_open")
        async def on_desktop_proxy_ws_open(data: dict) -> dict:
            workspace_id = uuid.UUID(data["workspace_id"])
            tunnel_id = data["tunnel_id"]
            try:
                return await self._desktop_proxy.open_tunnel(
                    workspace_id,
                    tunnel_id,
                    list(data.get("subprotocols") or []),
                )
            except (aiohttp.ClientError, OSError, RuntimeError, ValueError):
                # Always ACK a failed handshake so the browser can recover
                # immediately instead of waiting for the control RPC timeout.
                logger.warning(
                    "desktop_proxy_ws_open_failed",
                    workspace_id=str(workspace_id),
                    tunnel_id=tunnel_id,
                )
                return {"ok": False, "error": "Desktop connection unavailable"}

        @sio.on("desktop:proxy_ws_send")
        async def on_desktop_proxy_ws_send(data: dict) -> None:
            await self._desktop_proxy.send(
                data["tunnel_id"],
                text=data.get("text"),
                data=data.get("data"),
                encoding=data.get("encoding"),
            )

        @sio.on("desktop:proxy_ws_close")
        async def on_desktop_proxy_ws_close(data: dict) -> None:
            await self._desktop_proxy.close_tunnel(data["tunnel_id"])

        @sio.on("harness:desktop_action")
        async def on_harness_desktop_action(data: dict) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
            action = data.get("action", "")
            args = data.get("args") or {}
            task_key = f"harness:{request_id}"

            async def _run() -> None:
                try:
                    before = self._service.desktop.get_desktop_session(workspace_id)
                    result = await self._service.desktop.desktop_action(
                        workspace_id, action, args
                    )
                    if action in {"hold", "release"} and result.get("ok"):
                        await self._announce_desktop_change(
                            workspace_id, before, result
                        )
                    await sio.emit(
                        "harness:desktop_action_result",
                        {
                            "workspace_id": str(workspace_id),
                            "request_id": request_id,
                            **result,
                        },
                    )
                except asyncio.CancelledError:
                    # Cancelled via harness:cancel: no result is emitted;
                    # the backend waiter cleans up via its cancel path.
                    raise
                except Exception as exc:
                    await sio.emit(
                        "harness:desktop_action_result",
                        {
                            "workspace_id": str(workspace_id),
                            "request_id": request_id,
                            "error": str(exc),
                        },
                    )
                    logger.exception("harness_desktop_action_failed")
                finally:
                    self._running_tasks.pop(task_key, None)

            task = asyncio.create_task(_run())
            self._running_tasks[task_key] = task
            try:
                await task
            except asyncio.CancelledError:
                pass
